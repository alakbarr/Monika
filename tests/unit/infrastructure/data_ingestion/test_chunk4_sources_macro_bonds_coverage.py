"""Full-coverage unit tests for Chunk 4 of infrastructure/data_ingestion (sources/ macro/bond/commodities — 14 files)."""

from __future__ import annotations

import asyncio
import contextlib
import json
import logging
import runpy
import sys
import threading
import time
from datetime import UTC, datetime, timedelta
from pathlib import Path
from types import SimpleNamespace

import pandas as pd
import pytest

from monika.core.primitives import clock
from monika.infrastructure.data_ingestion.sources import (
    academic_search,
    bond_yields_fetcher,
    bps_stats,
    brent_yfinance,
    central_bank_watch,
    cftc_cot,
    eia_oil_inventory,
    fear_greed,
    fed_liquidity_h41_fetcher,
    fred_treasury_yield,
    gold_physical_radar,
    leading_survey_fetcher,
    market_stress_auction_fetcher,
    sovereign_yield_spreads,
)
from monika.infrastructure.database.domain_models.market import PriceOHLCV, VIXData
from monika.infrastructure.database.models import (
    BondYieldData,
    COTReport,
    EconomicReportDecomposition,
    InterestRate,
    MacroLiquidityCreditMetric,
    SystemConfig,
    TreasuryYield,
)


async def _ret(val: object) -> object:
    return val


class _AsyncContent:
    def __init__(self, chunks: list[bytes]) -> None:
        self._chunks = chunks

    async def iter_chunked(self, size: int):
        for ch in self._chunks:
            yield ch


class _AsyncHttpResp:
    def __init__(
        self,
        status: int = 200,
        json_data: object = None,
        chunks: list[bytes] | None = None,
        exc: Exception | None = None,
    ) -> None:
        self.status = status
        self._json = json_data
        self.content = _AsyncContent(chunks or [])
        self._exc = exc

    async def __aenter__(self) -> _AsyncHttpResp:
        if self._exc is not None:
            raise self._exc
        return self

    async def __aexit__(self, *a: object) -> None:
        return None

    async def json(self, content_type: str | None = None) -> object:
        return self._json


class _AsyncHttpSession:
    def __init__(self, seq_or_map: object) -> None:
        self._data = seq_or_map

    def get(self, url: str, **kwargs: object) -> _AsyncHttpResp:
        if callable(self._data):
            return self._data(url)
        if isinstance(self._data, dict):
            for k, v in self._data.items():
                if k in url:
                    return v.pop(0) if isinstance(v, list) else v
            return _AsyncHttpResp(404, {})
        nxt = self._data.pop(0)
        if isinstance(nxt, Exception):
            return _AsyncHttpResp(500, exc=nxt)
        return nxt


@pytest.mark.asyncio
async def test_academic_search_full_coverage(monkeypatch: pytest.MonkeyPatch) -> None:
    client = academic_search.AcademicSearchClient(timeout_seconds=5.0)
    empty_res = await client.search_papers("   ")
    assert empty_res["success"] is False and "empty" in empty_res["error"].lower()

    sample_atom = """<?xml version="1.0" encoding="UTF-8"?>
    <feed xmlns="http://www.w3.org/2005/Atom">
      <entry>
        <id>http://arxiv.org/abs/2401.0001</id>
        <title>Alpha\n  Modeling</title>
        <summary>Quant summary text.</summary>
        <published>2026-11-20T00:00:00Z</published>
        <author><name>Jane Doe</name></author>
        <author></author>
        <link href="http://arxiv.org/abs/2401.0001"/>
        <link title="pdf" href="http://arxiv.org/pdf/2401.0001.pdf"/>
      </entry>
      <entry>
        <link href="https://arxiv.org/abs/2401.0002"/>
        <link href="https://arxiv.org/abs/2401.0002-alt"/>
      </entry>
    </feed>
    """.encode("utf-8")

    with monkeypatch.context() as mp:
        mp.setattr(academic_search, "async_validate_request_url", lambda u: _ret(u))
        sess = _AsyncHttpSession(
            [
                _AsyncHttpResp(503),
                _AsyncHttpResp(200, chunks=[b"x" * (academic_search._MAX_ARXIV_BYTES + 1)]),
                _AsyncHttpResp(200, chunks=[sample_atom[:40], sample_atom[40:]]),
                asyncio.TimeoutError(),
            ]
        )
        mp.setattr(
            academic_search.HttpClientFactory,
            "get_instance",
            lambda: SimpleNamespace(get_public_session=lambda: _ret(sess)),
        )

        r_503 = await client.search_papers("volatility", sources=("arxiv",))
        assert r_503["status"] == 503 and r_503["success"] is False

        r_big = await client.search_papers("volatility", sources=("arxiv",))
        assert r_big["success"] is False and "exceeded" in r_big["error"]

        r_ok = await client.search_papers("volatility", max_results=2, sources=("arxiv",))
        assert r_ok["success"] is True and r_ok["total_results"] == 2
        assert r_ok["papers"][0]["url"] == "https://arxiv.org/pdf/2401.0001.pdf"
        assert r_ok["papers"][1]["title"] == "Untitled"

        r_to = await client.search_papers("volatility", sources=("arxiv",))
        assert r_to["error"] == "Search timed out"

    assert client._parse_atom_feed("<broken-xml") == []


@pytest.mark.asyncio
async def test_bond_yields_fetcher_full_coverage(db_session, monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.setenv("FRED_API_KEY", "")
    fetcher = bond_yields_fetcher.BondYieldFetcher(db_session, fred_api_key="")

    # Empty / bad / missing cols ECB CSV
    with monkeypatch.context() as mp:
        mp.setattr(bond_yields_fetcher, "fetch_with_retry", lambda *a, **kw: _ret(None))
        assert await fetcher._fetch_ecb_yield() == -1
        mp.setattr(bond_yields_fetcher, "fetch_with_retry", lambda *a, **kw: _ret("\x00bad"))
        assert await fetcher._fetch_ecb_yield() == -1
        mp.setattr(bond_yields_fetcher, "fetch_with_retry", lambda *a, **kw: _ret("COL1,COL2\n1,2\n"))
        assert await fetcher._fetch_ecb_yield() == -1

        # CSV WITHOUT DATA_TYPE_FM and >60 rows + bad values/dates + custom label vs DE_COMBINED
        rows_65 = ["TIME_PERIOD,OBS_VALUE"] + [
            f"2026-09-{(i % 28) + 1:02d},2.5" if i % 5 != 0 else "2026-09-01,." for i in range(65)
        ]
        rows_65.append("bad-date,3.1")
        mp.setattr(bond_yields_fetcher, "fetch_with_retry", lambda *a, **kw: _ret("\n".join(rows_65)))
        saved_no_fm = await fetcher._fetch_ecb_yield(label="DE_COMBINED")
        assert saved_no_fm > 0
        # Calling again sees all existing -> saved == 0
        assert await fetcher._fetch_ecb_yield(label="DE_COMBINED") == 0
        # <= 60 rows without DATA_TYPE_FM (185->189)
        mp.setattr(
            bond_yields_fetcher, "fetch_with_retry", lambda *a, **kw: _ret("TIME_PERIOD,OBS_VALUE\n2026-11-22,2.40\n")
        )
        assert await fetcher._fetch_ecb_yield(label="DE_COMBINED") == 1

        # CSV WITH DATA_TYPE_FM covering SR_2Y, SR_10Y, OTHER + label != DE_COMBINED & == DE_COMBINED
        fm_csv = "\n".join(
            [
                "TIME_PERIOD,OBS_VALUE,DATA_TYPE_FM",
                "2026-11-18,2.10,SR_2Y",
                "2026-11-18,2.45,SR_10Y",
                "2026-11-18,2.60,SR_30Y",
                "2026-11-19,2.65,SR_30Y",
            ]
        )
        mp.setattr(bond_yields_fetcher, "fetch_with_retry", lambda *a, **kw: _ret(fm_csv))
        assert await fetcher._fetch_ecb_yield(label="DE_COMBINED") >= 2
        assert await fetcher._fetch_ecb_yield(label="FR_10Y") == 4

        # pd.read_csv raising Exception branch
        mp.setattr(bond_yields_fetcher.pd, "read_csv", lambda *a, **kw: (_ for _ in ()).throw(ValueError("csv err")))
        assert await fetcher._fetch_ecb_yield() == -1

    # FRED series branches (empty, invalid values/dates, duplicate, success, exception)
    fetcher_key = bond_yields_fetcher.BondYieldFetcher(db_session, fred_api_key="test-fred")
    with monkeypatch.context() as mp:
        mp.setattr(bond_yields_fetcher, "fetch_with_retry", lambda *a, **kw: _ret(None))
        assert await fetcher_key._fetch_fred_bond_series("IRLTLT01JPM156N", "JP_10Y") == -1

        fred_payload = {
            "observations": [
                {"date": "2026-11-18", "value": "."},
                {"date": "2026-11-17", "value": "badfloat"},
                {"date": "bad-date", "value": "1.05"},
                {"date": "2026-11-15", "value": "1.10"},
                {"date": "2026-11-15", "value": "1.10"},  # dup in-memory
            ]
        }
        mp.setattr(bond_yields_fetcher, "fetch_with_retry", lambda *a, **kw: _ret(fred_payload))
        assert await fetcher_key._fetch_fred_bond_series("IRLTLT01JPM156N", "JP_10Y") == 1
        assert await fetcher_key._fetch_fred_bond_series("IRLTLT01JPM156N", "JP_10Y") == 0

    # Full fetch(): ECB error -> CBW raising -> FRED fallback (with error on 1 series) -> ECB cache hit -> 35s timeout
    with monkeypatch.context() as mp:
        mp.setattr(
            "monika.infrastructure.data_ingestion.sources.central_bank_watch.CentralBankWatchFetcher.fetch_sovereign_yields",
            lambda self, **kw: _ret({}),
        )
        mp.setattr(fetcher_key, "_fetch_ecb_yield", lambda *a, **kw: _ret(2))
        res_ok = await fetcher_key.fetch(cache_ttl_sec=300.0)
        assert res_ok["DE_10Y"] >= 1
        # Cached ECB hit + CBW raising + FRED mixed success/exception
        mp.setattr(
            "monika.infrastructure.data_ingestion.sources.central_bank_watch.CentralBankWatchFetcher.fetch_sovereign_yields",
            lambda self, **kw: (_ for _ in ()).throw(RuntimeError("cbw err")),
        )

        async def _fred_mix(sid: str, lbl: str) -> int:
            if lbl == "AU_10Y":
                raise RuntimeError("au err")
            return 1

        mp.setattr(fetcher_key, "_fetch_fred_bond_series", _fred_mix)
        res_cached = await fetcher_key.fetch(cache_ttl_sec=300.0)
        assert res_cached["DE_10Y"] == 1 and res_cached["AU_10Y"] == 0

        # ECB returns 0 saved (104->114) & -1 with CBW non-empty (121, 123) + no FRED key (140)
        fetcher_key._last_ecb_fetch_ts = 0.0
        mp.setattr(fetcher_key, "_fetch_ecb_yield", lambda *a, **kw: _ret(0))
        await fetcher_key.fetch(cache_ttl_sec=0.0)
        mp.setattr(
            "monika.infrastructure.data_ingestion.sources.central_bank_watch.CentralBankWatchFetcher.fetch_sovereign_yields",
            lambda self, **kw: _ret({"UK_10Y": 4.5}),
        )
        mp.setattr(fetcher_key, "_fetch_ecb_yield", lambda *a, **kw: _ret(-1))
        assert (await fetcher_key.fetch(cache_ttl_sec=0.0))["UK_10Y"] == 1
        # Cooldown active on next fresh instance: skips ECB remote call; all sources empty emits WARNING
        ecb_called_during_cooldown = False

        async def _should_not_run(*_a, **_kw):
            nonlocal ecb_called_during_cooldown
            ecb_called_during_cooldown = True
            return -1

        mp.setattr(fetcher, "_fetch_ecb_yield", _should_not_run)
        mp.setattr(
            "monika.infrastructure.data_ingestion.sources.central_bank_watch.CentralBankWatchFetcher.fetch_sovereign_yields",
            lambda self, **kw: _ret({}),
        )
        await fetcher.fetch(cache_ttl_sec=0.0)
        assert ecb_called_during_cooldown is False
        assert bond_yields_fetcher.BondYieldFetcher._ecb_consecutive_failures == 1

        # Reset cooldown before timeout & generic error branches, verify backoff progression & recovery
        bond_yields_fetcher.BondYieldFetcher.reset_ecb_cooldown()
        mp.setattr(
            fetcher_key, "_fetch_ecb_yield", lambda *a, **kw: (_ for _ in ()).throw(asyncio.TimeoutError("ecb to"))
        )
        await fetcher_key.fetch(cache_ttl_sec=0.0)
        assert bond_yields_fetcher.BondYieldFetcher._ecb_consecutive_failures == 1

        bond_yields_fetcher.BondYieldFetcher._ecb_cooldown_until = 0.0
        mp.setattr(fetcher_key, "_fetch_ecb_yield", lambda *a, **kw: (_ for _ in ()).throw(RuntimeError("ecb err")))
        await fetcher_key.fetch(cache_ttl_sec=0.0)
        assert bond_yields_fetcher.BondYieldFetcher._ecb_consecutive_failures == 2

        bond_yields_fetcher.BondYieldFetcher._ecb_cooldown_until = 0.0
        mp.setattr(fetcher_key, "_fetch_ecb_yield", lambda *a, **kw: _ret(1))
        res_recovered = await fetcher_key.fetch(cache_ttl_sec=0.0)
        assert res_recovered["DE_10Y"] >= 1
        assert bond_yields_fetcher.BondYieldFetcher._ecb_consecutive_failures == 0
        assert bond_yields_fetcher.BondYieldFetcher._ecb_cooldown_until == 0.0

        # Outer 35s timeout
        orig_timeout = asyncio.timeout

        @contextlib.asynccontextmanager
        async def _raise_outer_timeout(secs: float):
            if secs >= 30.0:
                raise TimeoutError("outer 35s")
            async with orig_timeout(secs):
                yield

        mp.setattr(bond_yields_fetcher.asyncio, "timeout", _raise_outer_timeout)
        assert (await fetcher.fetch())["DE_10Y"] == 0


@pytest.mark.asyncio
async def test_bps_brent_eia_fear_greed_gold_full_coverage(db_session, monkeypatch: pytest.MonkeyPatch) -> None:
    # 1. BPSStatsFetcher
    assert bps_stats._is_official_domain(None) is False
    assert bps_stats._is_official_domain("ftp://bps.go.id") is False
    assert bps_stats._is_official_domain("https://") is False
    assert bps_stats._is_official_domain("https://example.com") is False
    assert bps_stats._is_official_domain("https://sub.bps.go.id/data") is True
    with monkeypatch.context() as mp:
        mp.setattr(bps_stats, "urlparse", lambda u: (_ for _ in ()).throw(ValueError("bad url")))
        assert bps_stats._is_official_domain("https://bps.go.id") is False

    bps = bps_stats.BPSStatsFetcher()

    class _FakeBpsWS:
        def __init__(self, res: object = None, exc: Exception | None = None) -> None:
            self._res = res
            self._exc = exc

        async def search(self, query: str, max_results: int = 5) -> object:
            if self._exc is not None:
                raise self._exc
            return self._res

    with monkeypatch.context() as mp:
        mp.setattr(
            "monika.infrastructure.data_ingestion.sources.web_search.WebSearchService.get_instance",
            lambda *_a: _FakeBpsWS(
                {
                    "results": [
                        {"url": "https://evil.com", "snippet": "3.5%"},
                        {"url": "https://bps.go.id/1", "snippet": "no pct"},
                        {"url": "https://bps.go.id/2", "snippet": "15.0% too high"},
                        {"url": "https://bps.go.id/3", "content": "Inflasi 2,85%", "title": "BPS"},
                    ]
                }
            ),
        )
        assert (await bps.fetch_indonesia_inflation())["value_pct"] == 2.85

        mp.setattr(
            "monika.infrastructure.data_ingestion.sources.web_search.WebSearchService.get_instance",
            lambda *_a: _FakeBpsWS(
                {
                    "results": [
                        {"url": "https://evil.com", "snippet": "surplus 3.0 miliar"},
                        {"url": "https://bi.go.id/1", "snippet": "no match"},
                        {"url": "https://bi.go.id/2", "content": "Neraca defisit 1,25 billion USD", "title": "BI"},
                    ]
                }
            ),
        )
        tb = await bps.fetch_indonesia_trade_balance()
        assert tb["value_usd_billion"] == -1.25 and tb["surplus"] is False

        mp.setattr(
            "monika.infrastructure.data_ingestion.sources.web_search.WebSearchService.get_instance",
            lambda *_a: _FakeBpsWS({"results": []}),
        )
        assert (await bps.fetch_indonesia_inflation())["status"] == "unavailable"
        assert (await bps.fetch_indonesia_trade_balance())["status"] == "unavailable"

        mp.setattr(
            "monika.infrastructure.data_ingestion.sources.web_search.WebSearchService.get_instance",
            lambda *_a: _FakeBpsWS(exc=RuntimeError("ws down")),
        )
        assert (await bps.fetch_indonesia_inflation())["status"] == "unavailable"
        assert (await bps.fetch_indonesia_trade_balance())["status"] == "unavailable"

        # fetch_all_idr_macro: partial then all success
        mp.setattr(
            "monika.infrastructure.data_ingestion.scrapers.macro.bank_indonesia.BankIndonesiaFetcher.fetch_bi_rate",
            lambda self: _ret({"status": "success", "rate_pct": 6.0}),
        )
        mp.setattr(
            "monika.infrastructure.data_ingestion.scrapers.macro.bank_indonesia.BankIndonesiaFetcher.fetch_jisdor_rate",
            lambda self: _ret({"status": "success", "rate": 15900.0}),
        )
        assert (await bps.fetch_all_idr_macro())["status"] == "partial"

        mp.setattr(bps, "fetch_indonesia_inflation", lambda: _ret({"status": "success"}))
        mp.setattr(bps, "fetch_indonesia_trade_balance", lambda: _ret({"status": "success"}))
        assert (await bps.fetch_all_idr_macro())["status"] == "success"

    # 2. brent_yfinance
    try:
        clock.set_simulated_now(datetime(2026, 11, 20, 12, 0, tzinfo=UTC))
        with monkeypatch.context() as mp:
            mp.setattr(
                "monika.infrastructure.database.db.get_session", lambda: (_ for _ in ()).throw(RuntimeError("no db"))
            )
            assert await brent_yfinance.get_brent_price() is None

        db_session.add(
            PriceOHLCV(
                symbol="XBRUSD",
                timeframe="M15",
                timestamp=datetime(2026, 11, 20, 11, 30, tzinfo=UTC),
                open=0.0,
                high=0.0,
                low=0.0,
                close=0.0,
                volume=10.0,
            )
        )
        await db_session.flush()

        @contextlib.asynccontextmanager
        async def _use_sess():
            yield db_session

        with monkeypatch.context() as mp:
            mp.setattr("monika.infrastructure.database.db.get_session", _use_sess)
            assert await brent_yfinance.get_brent_price() is None

        db_session.add(
            PriceOHLCV(
                symbol="XBRUSD",
                timeframe="M15",
                timestamp=datetime(2026, 11, 20, 11, 45, tzinfo=UTC),
                open=72.0,
                high=73.0,
                low=71.5,
                close=72.8,
                volume=10.0,
            )
        )
        await db_session.flush()

        with monkeypatch.context() as mp:
            mp.setattr("monika.infrastructure.database.db.get_session", _use_sess)
            assert await brent_yfinance.get_brent_price() == pytest.approx(72.8)

        clock.reset_to_system_time()
        with monkeypatch.context() as mp:
            mp.setattr(
                "monika.infrastructure.database.db.get_session", lambda: (_ for _ in ()).throw(RuntimeError("no db"))
            )
            mp.setattr(
                "monika.infrastructure.data_ingestion.sources._yahoo_chart.fetch_yahoo_latest_close",
                lambda *a, **kw: _ret(73.25),
            )
            assert await brent_yfinance.get_brent_price() == pytest.approx(73.25)
            mp.setattr(
                "monika.infrastructure.data_ingestion.sources._yahoo_chart.fetch_yahoo_latest_close",
                lambda *a, **kw: _ret(None),
            )
            mp.setattr(
                brent_yfinance.yf,
                "Ticker",
                lambda sym: SimpleNamespace(history=lambda period="5d": pd.DataFrame({"Close": [74.5]})),
            )
            assert await brent_yfinance.get_brent_price() == pytest.approx(74.5)
            mp.setattr(
                brent_yfinance.yf, "Ticker", lambda sym: SimpleNamespace(history=lambda period="5d": pd.DataFrame())
            )
            assert await brent_yfinance.get_brent_price() is None
            mp.setattr(
                brent_yfinance.asyncio,
                "wait_for",
                lambda coro, timeout=20.0: (coro.close(), (_ for _ in ()).throw(asyncio.TimeoutError()))[1],
            )
            assert await brent_yfinance.get_brent_price() is None
            mp.setattr(
                brent_yfinance.asyncio,
                "wait_for",
                lambda coro, timeout=20.0: (coro.close(), (_ for _ in ()).throw(RuntimeError("yf err")))[1],
            )
            assert await brent_yfinance.get_brent_price() is None

        # 3. EIAInventoryFetcher
        monkeypatch.setenv("EIA_API_KEY", "")
        eia = eia_oil_inventory.EIAInventoryFetcher(db_session)
        assert "error" in await eia.fetch()
        monkeypatch.setenv("EIA_API_KEY", "eia-key")
        eia_live = eia_oil_inventory.EIAInventoryFetcher(db_session)
        with monkeypatch.context() as mp:
            mp.setattr(eia_oil_inventory, "fetch_with_retry", lambda *a, **kw: _ret(None))
            assert "no data" in (await eia_live.fetch())["error"]
            mp.setattr(eia_oil_inventory, "fetch_with_retry", lambda *a, **kw: _ret({"response": "bad"}))
            assert "invalid" in (await eia_live.fetch())["error"]
            mp.setattr(eia_oil_inventory, "fetch_with_retry", lambda *a, **kw: _ret({"response": {"data": []}}))
            assert "No inventory" in (await eia_live.fetch())["error"]
            mp.setattr(
                eia_oil_inventory,
                "fetch_with_retry",
                lambda *a, **kw: _ret({"response": {"data": ["x", {"value": None}, {"value": "bad"}]}}),
            )
            assert "No valid" in (await eia_live.fetch())["error"]

            for vals, exp_sig in [
                ([{"period": "2026-W47", "value": "420000"}], "neutral"),
                (
                    [{"period": "2026-W47", "value": "425000"}, {"period": "2026-W46", "value": "420000"}],
                    "bearish_supply",
                ),
                (
                    [{"period": "2026-W47", "value": "421000"}, {"period": "2026-W46", "value": "420000"}],
                    "mildly_bearish",
                ),
                (
                    [{"period": "2026-W47", "value": "415000"}, {"period": "2026-W46", "value": "420000"}],
                    "bullish_supply",
                ),
                (
                    [{"period": "2026-W47", "value": "419000"}, {"period": "2026-W46", "value": "420000"}],
                    "mildly_bullish",
                ),
            ]:
                mp.setattr(
                    eia_oil_inventory, "fetch_with_retry", lambda *a, v=vals, **kw: _ret({"response": {"data": v}})
                )
                assert (await eia_live.fetch())["market_signal"] == exp_sig

        # 4. FearGreedFetcher
        fg = fear_greed.FearGreedFetcher(db_session)
        for v in (10, 35, 50, 70, 90):
            assert fg._interpret(v)

        clock.set_simulated_now(datetime(2026, 11, 20, 12, 0, tzinfo=UTC))
        assert (await fg.fetch())["status"] == "unavailable"
        from sqlalchemy import delete as sa_del_vix

        for idx, vix_c in enumerate((35.0, 24.0, 20.0, 14.0, 5.0)):
            await db_session.execute(sa_del_vix(VIXData))
            db_session.add(VIXData(date=datetime(2026, 11, 10 + idx, tzinfo=UTC), close=vix_c))
            await db_session.flush()
            clock.set_simulated_now(datetime(2026, 11, 12 + idx, 18, 0, tzinfo=UTC))
            assert (await fg.fetch())["is_synthetic"] is True
        clock.reset_to_system_time()

        with monkeypatch.context() as mp:
            mp.setattr(fear_greed, "fetch_with_retry", lambda *a, **kw: _ret(None))
            assert "no data" in (await fg.fetch())["error"]
            mp.setattr(fear_greed, "fetch_with_retry", lambda *a, **kw: _ret({"data": "bad"}))
            assert "invalid" in (await fg.fetch())["error"]
            mp.setattr(fear_greed, "fetch_with_retry", lambda *a, **kw: _ret({"data": ["not-dict"]}))
            assert "empty" in (await fg.fetch())["error"]

            fg_items = [
                {"value": str(50 + i), "value_classification": "Neutral", "timestamp": str(i)} for i in range(7)
            ]
            mp.setattr(fear_greed, "fetch_with_retry", lambda *a, **kw: _ret({"data": fg_items[:2]}))
            assert (await fg.fetch())["wow_change"] is None
            mp.setattr(fear_greed, "fetch_with_retry", lambda *a, **kw: _ret({"data": fg_items}))
            assert (await fg.fetch())["wow_change"] == -6

        # 5. GoldPhysicalRadar
        class _GldClient:
            def __init__(self, code: int, payload: bytes | Exception) -> None:
                self._c = code
                self._p = payload

            def __enter__(self) -> _GldClient:
                return self

            def __exit__(self, *a: object) -> None:
                return None

            def get(self, url: str, headers: dict | None = None) -> object:
                if isinstance(self._p, Exception):
                    raise self._p
                return SimpleNamespace(status_code=self._c, content=self._p)

        with monkeypatch.context() as mp:
            mp.setattr(
                "monika.infrastructure.data_ingestion.sources._yahoo_chart.fetch_with_retry",
                lambda *a, **kw: _ret(None),
            )
            assert (await gold_physical_radar.GoldPhysicalRadar.fetch_radar()).is_available is False
            mp.setattr(
                "monika.infrastructure.data_ingestion.sources._yahoo_chart.fetch_public_url_sync",
                lambda *a, **kw: (200, "application/json", b"{}"),
            )
            assert gold_physical_radar.GoldPhysicalRadar.fetch_radar_sync().is_available is False
            mp.setattr(
                "monika.infrastructure.data_ingestion.sources._yahoo_chart.fetch_public_url_sync",
                lambda *a, **kw: (_ for _ in ()).throw(RuntimeError("gld err")),
            )
            assert gold_physical_radar.GoldPhysicalRadar.fetch_radar_sync().is_available is False

            for p, prev, exp_bias in [
                (255.0, 250.0, "ACCUMULATION"),
                (245.0, 250.0, "DISTRIBUTION"),
                (250.1, 250.0, "NEUTRAL"),
            ]:
                body = json.dumps(
                    {
                        "chart": {
                            "result": [
                                {
                                    "meta": {
                                        "regularMarketPrice": p,
                                        "chartPreviousClose": prev,
                                        "regularMarketVolume": 1000000,
                                    }
                                }
                            ]
                        }
                    }
                ).encode("utf-8")
                mp.setattr(
                    "monika.infrastructure.data_ingestion.sources._yahoo_chart.fetch_public_url_sync",
                    lambda *a, b=body, **kw: (200, "application/json", b),
                )
                assert gold_physical_radar.GoldPhysicalRadar.fetch_radar_sync().institutional_flow_bias == exp_bias
        assert gold_physical_radar._extract_gld_metrics({"meta": "bad"}) is None

        from monika.infrastructure.data_ingestion.sources import _yahoo_chart

        assert _yahoo_chart._finite_pos_float("not-a-float") is None
        assert _yahoo_chart.extract_yahoo_price_and_prev_close({"meta": "bad"}) is None
        assert _yahoo_chart.extract_yahoo_price_and_prev_close(
            {"meta": {"regularMarketPrice": 100.0}, "indicators": {"quote": "bad"}}
        ) == (100.0, 100.0)
        assert _yahoo_chart.extract_yahoo_price_and_prev_close(
            {"meta": {"regularMarketPrice": 100.0}, "indicators": {"quote": [{"close": [99.0]}]}}
        ) == (100.0, 100.0)
        assert _yahoo_chart.extract_yahoo_price_and_prev_close(
            {"meta": {"regularMarketPrice": 100.0, "previousClose": 99.5}}
        ) == (100.0, 99.5)
        assert _yahoo_chart.extract_yahoo_price_and_prev_close(
            {"meta": {"regularMarketPrice": 100.0}, "indicators": {"quote": [{"close": [97.0, 98.5, 100.0]}]}}
        ) == (100.0, 98.5)
    finally:
        clock.reset_to_system_time()


@pytest.mark.asyncio
async def test_cbw_and_cftc_cot_full_coverage(db_session, monkeypatch: pytest.MonkeyPatch) -> None:
    orig_cache = central_bank_watch.CentralBankWatchFetcher._sovereign_yields_cache
    try:
        central_bank_watch.CentralBankWatchFetcher._sovereign_yields_cache = (0.0, {})
        cbw = central_bank_watch.CentralBankWatchFetcher(db_session)

        with monkeypatch.context() as mp:
            mp.setattr(central_bank_watch, "fetch_with_retry", lambda *a, **kw: _ret(None))
            assert await cbw.fetch_expectations() == {}
            assert await cbw.fetch_sovereign_yields() == {}

            cbw_html = """
            <div class="cb-card fed">
              <p class="cb-meeting-date">2026-12-18</p>
              <p class="current-rate">4.50%</p>
              <div class="prob-display">
                <div class="prob-item">Hike 5.0%</div>
                <div class="prob-item">No Change 85.0%</div>
                <div class="prob-item">Cut 10.0%</div>
                <div class="prob-item">Other</div>
              </div>
            </div>
            <div class="cb-card ecb">
              <p class="cb-meeting-date">invalid-date</p>
              <p class="current-rate">no pct</p>
            </div>
            <div class="cb-card boe"></div>
            """
            # Add pre-existing FED InterestRate & CentralBankRateExpectation to exercise update/unchanged/new rate row
            db_session.add(
                InterestRate(bank="FED", rate_percent=4.75, effective_date=datetime(2026, 10, 1, tzinfo=UTC))
            )
            db_session.add(
                InterestRate(bank="BOE", rate_percent=4.50, effective_date=datetime(2026, 10, 1, tzinfo=UTC))
            )
            await db_session.flush()

            orig_exec = db_session.execute

            async def _boj_boom_exec(stmt: object, *a: object, **kw: object):
                if "interest_rates" in str(stmt):
                    raise RuntimeError("ir sync err")
                return await orig_exec(stmt, *a, **kw)

            mp.setattr(central_bank_watch, "fetch_with_retry", lambda *a, **kw: _ret(cbw_html))
            res_exp = await cbw.fetch_expectations()
            assert "FED" in res_exp and "ECB" in res_exp
            # Second run with UTC Z meeting date (170->175) hits dedup update & InterestRate unchanged branch
            cbw_html_utc = cbw_html.replace("2026-12-18", "2026-12-18T12:00:00Z")
            mp.setattr(central_bank_watch, "fetch_with_retry", lambda *a, **kw: _ret(cbw_html_utc))
            res_exp2 = await cbw.fetch_expectations()
            assert res_exp2["FED"]["current_rate"] == 4.5

            # Outer card parse exception + inner InterestRate exception
            html_boom = '<div class="cb-card fed"><p class="cb-meeting-date">2026-12-18</p><p class="current-rate">4.5%</p></div>'
            mp.setattr(central_bank_watch, "fetch_with_retry", lambda *a, **kw: _ret(html_boom))
            with monkeypatch.context() as mp2:
                mp2.setattr(
                    central_bank_watch,
                    "re",
                    SimpleNamespace(search=lambda *a: (_ for _ in ()).throw(RuntimeError("card err"))),
                )
                assert await cbw.fetch_expectations() == {}

            # Inject CentralBankRateExpectation DB exception (291-292) & direct parser helper coverage
            assert central_bank_watch._parse_cbw_expectations_html("\x00") == []
            assert central_bank_watch._parse_cbw_yields_html("\x00") is None
            assert len(central_bank_watch._parse_cbw_expectations_html(cbw_html)) == 3
            assert central_bank_watch._cbw_parse_html("<body><p>ok</p></body>") is not None

            async def _cb_exp_boom_exec(stmt: object, *a: object, **kw: object):
                if "central_bank_rate_expectations" in str(stmt):
                    raise RuntimeError("exp query err")
                return await orig_exec(stmt, *a, **kw)

            mp.setattr(db_session, "execute", _cb_exp_boom_exec)
            html_boj = (
                '<div class="cb-card boj"><p class="cb-meeting-date">2026-12-19</p>'
                '<p class="current-rate">0.50%</p></div>'
            )
            mp.setattr(central_bank_watch, "fetch_with_retry", lambda *a, **kw: _ret(html_boj))
            assert await cbw.fetch_expectations() == {}

            # Inject InterestRate exception cleanly + new bank (RBA) with cur_rate > 0 (186-192)
            mp.setattr(db_session, "execute", _boj_boom_exec)
            mp.setattr(central_bank_watch, "fetch_with_retry", lambda *a, **kw: _ret(html_boj))
            assert "BOJ" in await cbw.fetch_expectations()
            mp.setattr(db_session, "execute", orig_exec)

            html_rba = '<div class="cb-card rba"><p class="cb-meeting-date">2026-12-20</p><p class="current-rate">3.85%</p></div>'
            mp.setattr(central_bank_watch, "fetch_with_retry", lambda *a, **kw: _ret(html_rba))
            assert "RBA" in await cbw.fetch_expectations()

            # Yield curve HTML branches
            mp.setattr(central_bank_watch, "fetch_with_retry", lambda *a, **kw: _ret("<html>no table</html>"))
            assert await cbw.fetch_sovereign_yields(force=True) == {}

            yld_empty_html = "<table><tbody><tr><td>short</td></tr></tbody></table>"
            mp.setattr(central_bank_watch, "fetch_with_retry", lambda *a, **kw: _ret(yld_empty_html))
            assert await cbw.fetch_sovereign_yields(force=True) == {}

            yld_html = """
            <table><tbody>
              <tr><td>short</td></tr>
              <tr><td>United States</td><td>a</td><td>b</td><td>4.10</td><td>4.35</td></tr>
              <tr><td>United States</td><td>a</td><td>b</td><td>-</td><td>-</td></tr>
              <tr><td>Germany</td><td>a</td><td>b</td><td>2.05</td><td>2.30</td></tr>
              <tr><td>Germany</td><td>a</td><td>b</td><td>-</td><td>-</td></tr>
              <tr><td>United Kingdom</td><td>a</td><td>b</td><td>4.15</td><td>4.45</td></tr>
              <tr><td>United Kingdom</td><td>a</td><td>b</td><td>-</td><td>-</td></tr>
              <tr><td>Australia</td><td>a</td><td>b</td><td>3.95</td><td>4.25</td></tr>
              <tr><td>Australia</td><td>a</td><td>b</td><td>-</td><td>-</td></tr>
              <tr><td>Japan</td><td>a</td><td>b</td><td>0.55</td><td>-</td></tr>
              <tr><td>Japan</td><td>a</td><td>b</td><td>-</td><td>1.05</td></tr>
              <tr><td>Japan</td><td>a</td><td>b</td><td>-</td><td>-</td></tr>
              <tr><td>Canada</td><td>a</td><td>b</td><td>3.00</td><td>3.25</td></tr>
              <tr><td>Brazil</td><td>a</td><td>b</td><td>bad</td><td>bad</td></tr>
            </tbody></table>
            """
            mp.setattr(central_bank_watch, "fetch_with_retry", lambda *a, **kw: _ret(yld_html))
            res_all = await cbw.fetch_all(cache_ttl_sec=0.0)
            assert res_all["yields"]["US_10Y"] == 4.35 and res_all["yields"]["JP_2Y"] == 0.55
            # Run again to hit update existing BondYieldData + then hit cache
            await cbw.fetch_sovereign_yields(force=True)
            assert (await cbw.fetch_sovereign_yields(force=False, cache_ttl_sec=300.0))["US_10Y"] == 4.35

        # 2. CFTCCOTFetcher
        assert cftc_cot.CFTCCOTFetcher._parse_date(None) is None
        assert cftc_cot.CFTCCOTFetcher._parse_date("bad-date") is None
        assert cftc_cot.CFTCCOTFetcher._int(None) == 0
        assert cftc_cot.CFTCCOTFetcher._int("1,234") == 1234
        assert cftc_cot.CFTCCOTFetcher._int("abc") == 0

        cot_empty = cftc_cot.CFTCCOTFetcher(db_session, {"markets": {}})
        assert await cot_empty.fetch_all() == 0

        cot = cftc_cot.CFTCCOTFetcher(db_session, {"markets": {"gold": "088691", "eur": "099741", "gbp": "096742"}})
        with monkeypatch.context() as mp:
            mp.setattr(
                "monika.infrastructure.network.http_client_factory.HttpClientFactory.get_instance",
                lambda: SimpleNamespace(get_public_session=lambda: _ret(object())),
            )

            async def _cot_retry(url: str, **kw: object):
                if "088691" in str(kw.get("params", "")):
                    return [
                        "not-dict",
                        {"report_date_as_yyyy_mm_dd": ""},
                        {
                            "report_date_as_yyyy_mm_dd": "2026-11-17T00:00:00.000",
                            "swap_positions_long_all": "100",
                            "swap_positions_short_all": "50",
                            "other_rept_positions_long_all": "20",
                            "other_rept_positions_short_all": "10",
                            "m_money_positions_long_all": "200",
                            "m_money_positions_short_all": "100",
                        },
                        {
                            "report_date_as_yyyy_mm_dd": "2026-11-10",
                            "dealer_positions_long": "10",
                            "dealer_positions_short": "5",
                            "asset_mgr_positions_long": "30",
                            "asset_mgr_positions_short": "15",
                            "lev_money_positions_long": "40",
                            "lev_money_positions_short": "20",
                        },
                    ]
                if "099741" in str(kw.get("params", "")):
                    return {"unexpected": "dict"}
                raise RuntimeError("gbp err")

            mp.setattr(cftc_cot, "fetch_with_retry", _cot_retry)
            assert await cot.fetch_all() == 2
            # Run again -> hits consecutive_existing >= 2 early break + rollback branch on gbp err
            assert await cot.fetch_all() == 0

            # Timeout in prefetch (108-109) + per-market save exception calling rollback (128-134)
            orig_to = asyncio.timeout

            @contextlib.asynccontextmanager
            async def _cot_to(secs: float):
                if secs == 20.0:
                    raise asyncio.TimeoutError("cot prefetch to")
                async with orig_to(secs):
                    yield

            mp.setattr(cftc_cot.asyncio, "timeout", _cot_to)
            mp.setattr(cftc_cot, "fetch_with_retry", lambda *a, **kw: _ret(None))
            assert await cot.fetch_all() == 0
            mp.setattr(cot, "_fetch_and_save", lambda *a: (_ for _ in ()).throw(RuntimeError("save err")))
            mp.setattr(db_session, "rollback", lambda: (_ for _ in ()).throw(RuntimeError("rb err")))
            assert await cot.fetch_all() == 0

        # __main__ & _test() coverage (win32 + linux branch 344)
        with monkeypatch.context() as mp:

            @contextlib.asynccontextmanager
            async def _cot_main_sess():
                yield db_session

            mp.setattr("dotenv.load_dotenv", lambda *a, **kw: True)
            mp.setattr("monika.infrastructure.database.db.init_db", lambda: _ret(None))
            mp.setattr("monika.infrastructure.database.db.get_session", _cot_main_sess)
            mp.setattr(
                "monika.infrastructure.network.http_client_factory.HttpClientFactory.get_instance",
                lambda: SimpleNamespace(get_public_session=lambda: _ret(object())),
            )
            mp.setattr(cftc_cot, "fetch_with_retry", lambda *a, **kw: _ret([]))
            assert cftc_cot.__file__ is not None
            cot_th = threading.Thread(target=lambda: runpy.run_path(cftc_cot.__file__, run_name="__main__"))
            cot_th.start()
            cot_th.join(timeout=10.0)
            mp.setattr(sys, "platform", "linux")
            cot_th2 = threading.Thread(target=lambda: runpy.run_path(cftc_cot.__file__, run_name="__main__"))
            cot_th2.start()
            cot_th2.join(timeout=10.0)
    finally:
        central_bank_watch.CentralBankWatchFetcher._sovereign_yields_cache = orig_cache


@pytest.mark.asyncio
async def test_fed_liquidity_leading_survey_and_market_stress_full_coverage(
    db_session, monkeypatch: pytest.MonkeyPatch, caplog: pytest.LogCaptureFixture
) -> None:
    try:
        sim_now = datetime(2026, 11, 20, 12, 0, tzinfo=UTC)
        clock.set_simulated_now(sim_now)

        # 1. FedLiquidityH41Fetcher
        monkeypatch.setenv("FRED_API_KEY", "")
        liq = fed_liquidity_h41_fetcher.FedLiquidityH41Fetcher(db_session)
        assert (await liq.fetch_and_store_liquidity())["status"] == "unavailable"

        # Seed prior records to test EXPANSIONARY vs CONTRACTIONARY + TGA >800 / <=800 + RRP <250 / >=250
        res_l1 = await liq.fetch_and_store_liquidity(
            record_date=sim_now - timedelta(days=7),
            walcl_override_b=7000.0,
            tga_override_b=850.0,
            rrp_override_b=300.0,
        )
        assert res_l1["status"] == "available" and res_l1["regime"] == "CONTRACTIONARY"

        res_l2 = await liq.fetch_and_store_liquidity(
            record_date=sim_now,
            walcl_override_b=7200.0,
            tga_override_b=700.0,
            rrp_override_b=150.0,
        )
        assert res_l2["regime"] == "EXPANSIONARY" and res_l2["delta_billions"] is not None

        # Live FRED path: 200 ok + bad float + non-200 + outer exception
        liq_live = fed_liquidity_h41_fetcher.FedLiquidityH41Fetcher(db_session, api_key="fkey")
        with monkeypatch.context() as mp:
            sess_ok = _AsyncHttpSession(
                {
                    "WALCL": [_AsyncHttpResp(200, {"observations": [{"value": "7100000"}]})],
                    "WTREGEN": [_AsyncHttpResp(200, {"observations": [{"value": "800000"}]})],
                    "RRPONTSYD": [_AsyncHttpResp(200, {"observations": [{"value": "200.0"}]})],
                }
            )
            mp.setattr(
                "monika.infrastructure.network.http_client_factory.HttpClientFactory.get_instance",
                lambda: SimpleNamespace(get_public_session=lambda: _ret(sess_ok)),
            )
            res_live = await liq_live.fetch_and_store_liquidity(record_date=sim_now + timedelta(days=1))
            assert res_live["status"] == "available"

            from monika.infrastructure.data_ingestion.sources._fred_client import FREDClientCoordinator
            from monika.infrastructure.llm.rate_limiting import http_retry as _http_retry

            mp.setattr(_http_retry.asyncio, "sleep", lambda _s: _ret(None))
            FREDClientCoordinator.get_instance().configure(min_interval_seconds=0.0)
            sess_bad = _AsyncHttpSession(
                {
                    "WALCL": [_AsyncHttpResp(200, {"observations": [{"value": "bad"}]})],
                    "WTREGEN": [_AsyncHttpResp(500, {}) for _ in range(4)],
                    "RRPONTSYD": [_AsyncHttpResp(200, {"observations": []})],
                }
            )
            mp.setattr(
                "monika.infrastructure.network.http_client_factory.HttpClientFactory.get_instance",
                lambda: SimpleNamespace(get_public_session=lambda: _ret(sess_bad)),
            )
            assert (await liq_live.fetch_and_store_liquidity())["status"] == "unavailable"
            _http_retry._CIRCUIT_BREAKER.clear()
            _http_retry._CIRCUIT_BREAKER_FAILURES.clear()

            mp.setattr(
                "monika.infrastructure.network.http_client_factory.HttpClientFactory.get_instance",
                lambda: (_ for _ in ()).throw(RuntimeError("pool down")),
            )
            assert (await liq_live.fetch_and_store_liquidity())["status"] == "unavailable"

        # 2. LeadingSurveyFetcher
        ls = leading_survey_fetcher.LeadingSurveyFetcher(db_session)
        assert await ls.fetch_and_store_surveys(period="2099-01") == []
        assert (await ls.get_global_pmi_summary(period="2099-01"))["status"] == "unavailable"

        monkeypatch.setenv("FRED_API_KEY", "fkey")
        with monkeypatch.context() as mp:
            sess_ls = _AsyncHttpSession(
                {
                    "UMCSENT": [_AsyncHttpResp(200, {"observations": [{"value": "72.0"}, {"value": "70.0"}]})],
                    "MICH": [_AsyncHttpResp(200, {"observations": []})],
                }
            )
            mp.setattr(
                "monika.infrastructure.network.http_client_factory.HttpClientFactory.get_instance",
                lambda: SimpleNamespace(get_public_session=lambda: _ret(sess_ls)),
            )
            assert len(await ls.fetch_and_store_surveys(period="2026-10")) == 1

            from monika.infrastructure.data_ingestion.sources._fred_client import FREDClientCoordinator
            from monika.infrastructure.llm.rate_limiting import http_retry as _http_retry

            mp.setattr(_http_retry.asyncio, "sleep", lambda _s: _ret(None))
            FREDClientCoordinator.get_instance().configure(min_interval_seconds=0.0)
            sess_ls_err = _AsyncHttpSession(
                {
                    "UMCSENT": [_AsyncHttpResp(500, exc=RuntimeError("um err"))],
                    "MICH": [_AsyncHttpResp(500, {}) for _ in range(4)],
                }
            )
            mp.setattr(
                "monika.infrastructure.network.http_client_factory.HttpClientFactory.get_instance",
                lambda: SimpleNamespace(get_public_session=lambda: _ret(sess_ls_err)),
            )
            assert await ls.fetch_and_store_surveys(period="2026-09") == []
            _http_retry._CIRCUIT_BREAKER.clear()
            _http_retry._CIRCUIT_BREAKER_FAILURES.clear()

            mp.setattr(
                "monika.infrastructure.network.http_client_factory.HttpClientFactory.get_instance",
                lambda: (_ for _ in ()).throw(RuntimeError("ls pool err")),
            )
            assert await ls.fetch_and_store_surveys(period="2026-08") == []

        # get_global_pmi_summary: None values (218-226), empty -> fetch -> populated regions -> explicit GLOBAL
        with monkeypatch.context() as mp:
            mp.setattr(
                db_session,
                "execute",
                lambda stmt, *a, **kw: _ret(
                    SimpleNamespace(
                        scalars=lambda: SimpleNamespace(
                            all=lambda: [
                                SimpleNamespace(
                                    value_actual=None,
                                    value_previous=None,
                                    mom_change=None,
                                    country="US",
                                    currency="USD",
                                    component_name="US PMI",
                                )
                            ]
                        )
                    )
                ),
            )
            assert (await ls.get_global_pmi_summary(period="2026-11"))["status"] == "unavailable"

        # Empty on first select -> fetch_and_store_surveys fills records -> refetched returns available!
        with monkeypatch.context() as mp:
            mp.setattr(
                ls,
                "fetch_and_store_surveys",
                lambda period=None: (
                    db_session.add(
                        EconomicReportDecomposition(
                            report_type="GLOBAL_PMI",
                            country="DE",
                            currency="EUR",
                            period="2026-07",
                            release_date=sim_now,
                            component_name="DE PMI",
                            category="leading",
                            value_actual=48.0,
                        )
                    ),
                    _ret([]),
                )[1],
            )
            assert (await ls.get_global_pmi_summary(period="2026-07"))["status"] == "available"

        await ls.fetch_and_store_surveys(
            period="2026-11",
            survey_metrics=[
                {
                    "report_type": "GLOBAL_PMI",
                    "country": "US",
                    "component_name": "US PMI",
                    "value_actual": 51.5,
                    "value_previous": 50.5,
                    "mom_change": 1.0,
                },
                {
                    "report_type": "GLOBAL_PMI",
                    "country": "EU",
                    "component_name": "EU PMI",
                    "value_actual": 47.0,
                    "value_previous": 48.0,
                    "mom_change": -1.0,
                },
            ],
        )
        summary_mix = await ls.get_global_pmi_summary(period="2026-11")
        assert summary_mix["status"] == "available" and summary_mix["global_composite_pmi"] == 49.2

        await ls.fetch_and_store_surveys(
            period="2026-12",
            survey_metrics=[
                {
                    "report_type": "GLOBAL_PMI",
                    "country": "GLOBAL",
                    "component_name": "JPM Global Manufacturing PMI",
                    "value_actual": 52.0,
                },
            ],
        )
        assert (await ls.get_global_pmi_summary(period="2026-12"))["global_regime"] == "EXPANSION (>50)"

        # 3. MarketStressAuctionFetcher
        ms = market_stress_auction_fetcher.MarketStressAuctionFetcher(db_session, api_key="mkey")
        with monkeypatch.context() as mp:
            td_good = [
                {
                    "securityType": "Note",
                    "securityTerm": "10-Year",
                    "highYield": "4.25",
                    "bidToCoverRatio": "2.65",
                    "totalAccepted": "1000",
                    "indirectBidderAccepted": "700",
                    "issueDate": "2026-11-18",
                }
            ]
            td_bad = [
                {
                    "securityType": "Note",
                    "securityTerm": "10-Year",
                    "highYield": "bad",
                    "bidToCoverRatio": "bad",
                    "totalAccepted": "0",
                    "indirectBidderAccepted": "0",
                    "issueDate": "bad-date",
                }
            ]
            td_sess = _AsyncHttpSession(
                [
                    _AsyncHttpResp(200, td_good),
                    _AsyncHttpResp(200, td_bad),
                    _AsyncHttpResp(200, {"not": "list"}),
                    _AsyncHttpResp(200, [{"securityType": "Bill", "securityTerm": "13-Week"}]),
                    _AsyncHttpResp(200, [{"securityType": "Note", "securityTerm": "10-Year"}]),
                    _AsyncHttpResp(500, exc=RuntimeError("td down")),
                ]
            )
            mp.setattr(
                market_stress_auction_fetcher.HttpClientFactory,
                "get_instance",
                lambda: SimpleNamespace(get_public_session=lambda: _ret(td_sess)),
            )
            with caplog.at_level(logging.INFO, logger=market_stress_auction_fetcher.logger.name):
                caplog.clear()
                a1 = await ms.fetch_and_store_treasury_auction("10Y", when_issued_yield=4.26)
                assert a1["regime"] == "STRONG_DEMAND"
                assert "Indirect=70.0%" in caplog.text
                caplog.clear()
                for _ in range(3):
                    assert (await ms.fetch_and_store_treasury_auction("10Y"))["status"] == "unavailable"
                assert "Indirect=N/A" in caplog.text
                assert "Indirect=None%" not in caplog.text
            assert (await ms.fetch_and_store_treasury_auction("10Y", indirect_bidder_pct=50.0))[
                "status"
            ] == "unavailable"
            assert (await ms.fetch_and_store_treasury_auction("10Y"))["status"] == "unavailable"

        a2 = await ms.fetch_and_store_treasury_auction(
            "10Y",
            record_date=sim_now + timedelta(days=2),
            high_yield=4.40,
            when_issued_yield=4.35,
            bid_to_cover=2.3,
            indirect_bidder_pct=55.0,
        )
        assert a2["regime"] == "WEAK_TAIL" and a2["change_value"] is not None
        a_norm = await ms.fetch_and_store_treasury_auction(
            "10Y",
            record_date=sim_now + timedelta(days=5),
            high_yield=4.355,
            when_issued_yield=4.35,
            bid_to_cover=2.5,
            indirect_bidder_pct=55.0,
        )
        assert a_norm["regime"] == "NORMAL"
        a_nowi = await ms.fetch_and_store_treasury_auction(
            "10Y",
            record_date=sim_now + timedelta(days=6),
            high_yield=4.30,
        )
        assert a_nowi["regime"] == "NORMAL"

        # Credit & money market
        with monkeypatch.context() as mp:
            from monika.infrastructure.data_ingestion.sources._fred_client import FREDClientCoordinator
            from monika.infrastructure.llm.rate_limiting import http_retry as _http_retry

            mp.setattr(_http_retry.asyncio, "sleep", lambda _s: _ret(None))
            cm_sess = _AsyncHttpSession(
                {
                    "BAMLH0A0HYM2": [
                        _AsyncHttpResp(200, {"observations": [{"value": "4.80"}]}),
                        _AsyncHttpResp(200, {"observations": [{"value": "bad"}]}),
                        _AsyncHttpResp(500),
                        _AsyncHttpResp(500),
                        _AsyncHttpResp(500),
                        _AsyncHttpResp(500),
                        _AsyncHttpResp(200, {"observations": []}),
                    ],
                    "SOFR": [
                        _AsyncHttpResp(200, {"observations": [{"value": "4.55"}]}),
                        _AsyncHttpResp(200, {"observations": [{"value": "bad"}]}),
                        _AsyncHttpResp(200, {"observations": []}),
                    ],
                }
            )
            mp.setattr(
                market_stress_auction_fetcher.HttpClientFactory,
                "get_instance",
                lambda: SimpleNamespace(get_public_session=lambda: _ret(cm_sess)),
            )
            FREDClientCoordinator.reset()
            FREDClientCoordinator.get_instance().configure(min_interval_seconds=0.0)
            cm1 = await ms.fetch_and_store_credit_and_money_market(record_date=sim_now - timedelta(days=1))
            assert len(cm1) == 2 and cm1[0]["regime"] == "STRESS"
            FREDClientCoordinator.reset()
            FREDClientCoordinator.get_instance().configure(min_interval_seconds=0.0)
            assert await ms.fetch_and_store_credit_and_money_market() == []
            # HY 500 with sofr_override (221->231, 231->248), then empty observations on both (224->231, 239->248)
            FREDClientCoordinator.reset()
            FREDClientCoordinator.get_instance().configure(min_interval_seconds=0.0)
            assert (
                len(
                    await ms.fetch_and_store_credit_and_money_market(
                        record_date=sim_now + timedelta(days=7), sofr_override=4.45
                    )
                )
                == 1
            )
            FREDClientCoordinator.reset()
            FREDClientCoordinator.get_instance().configure(min_interval_seconds=0.0)
            assert await ms.fetch_and_store_credit_and_money_market() == []
            _http_retry._CIRCUIT_BREAKER.clear()
            _http_retry._CIRCUIT_BREAKER_FAILURES.clear()

            mp.setattr(
                market_stress_auction_fetcher.HttpClientFactory,
                "get_instance",
                lambda: (_ for _ in ()).throw(RuntimeError("cm err")),
            )
            assert await ms.fetch_and_store_credit_and_money_market() == []

        cm_elev = await ms.fetch_and_store_credit_and_money_market(
            record_date=sim_now + timedelta(days=3), hy_oas_override=400.0, sofr_override=4.50
        )
        assert cm_elev[0]["regime"] == "ELEVATED" and cm_elev[1]["change_value"] is not None
        cm_ben = await ms.fetch_and_store_credit_and_money_market(
            record_date=sim_now + timedelta(days=4), hy_oas_override=310.0, sofr_override=None
        )
        assert cm_ben[0]["regime"] == "BENIGN"
    finally:
        clock.reset_to_system_time()


@pytest.mark.asyncio
async def test_fred_and_sovereign_spreads_full_coverage(db_session, monkeypatch: pytest.MonkeyPatch) -> None:
    # 1. FREDDataFetcher
    assert fred_treasury_yield.FREDDataFetcher._parse_date("") is None
    assert fred_treasury_yield.FREDDataFetcher._parse_date("bad-date") is None

    fred_no_key = fred_treasury_yield.FREDDataFetcher(db_session, {"series": {"x": "DGS10"}}, api_key="")
    assert await fred_no_key.fetch_all() == {"treasury": 0, "interest_rates": 0, "macro_metrics": 0}

    cfg = {
        "series": {
            "discontinued": "BOERUKM",
            "macro_walcl": "WALCL",
            "liquidity_custom": "CUSTOM_LIQ",
            "treasury_10y": "DGS10",
            "treasury_4y": "CUSTOM_T4Y",
            "fed_rate": "FEDFUNDS",
            "custom_rate": "CUSTOM_RATE",
            "unknown_id": "SOME_UNKNOWN",
        }
    }
    fred = fred_treasury_yield.FREDDataFetcher(db_session, cfg, api_key="fkey")
    with monkeypatch.context() as mp:
        mp.setattr(
            "monika.infrastructure.network.http_client_factory.HttpClientFactory.get_instance",
            lambda: SimpleNamespace(get_public_session=lambda: _ret(object())),
        )

        async def _fred_retry(url: str, params: dict | None = None, **kw: object):
            sid = (params or {}).get("series_id", "")
            if sid in ("WALCL", "CUSTOM_LIQ"):
                return {
                    "observations": [
                        {"date": ""},
                        {"date": "2026-11-18", "value": "."},
                        {"date": "2026-11-18", "value": "bad"},
                        {"date": "2026-11-18", "value": "500.0"},
                    ]
                }
            if sid in ("DGS10", "CUSTOM_T4Y"):
                return {
                    "observations": [
                        {"date": ""},
                        {"date": "2026-11-18", "value": "ND"},
                        {"date": "2026-11-18", "value": "bad"},
                        {"date": "2026-11-18", "value": "4.25"},
                    ]
                }
            if sid == "FEDFUNDS":
                return {"observations": [{"date": "2026-11-18", "value": "4.50"}]}
            if sid == "CUSTOM_RATE":
                return {"observations": [{"date": "2026-11-18", "value": "3.00"}]}
            if sid == "SOME_UNKNOWN":
                return {"observations": "not-a-list"}
            return None

        mp.setattr(fred_treasury_yield, "fetch_with_retry", _fred_retry)
        res1 = await fred.fetch_all()
        assert res1 == {"treasury": 2, "interest_rates": 2, "macro_metrics": 2}
        # _obs_cache is retained after fetch_all() (not cleared in finally); second fetch_all() hits cache
        assert fred._obs_cache.get("DGS10") is not None
        mp.setattr(
            fred_treasury_yield,
            "fetch_with_retry",
            lambda *a, **kw: (_ for _ in ()).throw(AssertionError("expected cache hit without HTTP call")),
        )
        mp.setattr(
            "monika.infrastructure.data_ingestion.sources.circuit_breaker.record_feed_heartbeat",
            lambda *a, **kw: (_ for _ in ()).throw(RuntimeError("hb err")),
        )
        res2 = await fred.fetch_all()
        assert res2 == {"treasury": 0, "interest_rates": 0, "macro_metrics": 0}

        # Invalid/empty interest rate obs branches (287, 292, 296, 300-301, 420->422) on distinct uncached series
        fred_neg = fred_treasury_yield.FREDDataFetcher(db_session, cfg, api_key="fkey")
        mp.setattr(fred_treasury_yield, "fetch_with_retry", lambda *a, **kw: _ret(None))
        assert await fred_neg._fetch_interest_rate("FEDFUNDS_NONE", "FED") == 0
        mp.setattr(fred_treasury_yield, "fetch_with_retry", lambda *a, **kw: _ret({"observations": []}))
        assert await fred_neg._call_fred("FRED_EMPTY_OBS") == []
        mp.setattr(
            fred_treasury_yield,
            "fetch_with_retry",
            lambda *a, **kw: _ret({"observations": [{"date": "2026-11-18", "value": "."}]}),
        )
        assert await fred_neg._fetch_interest_rate("FEDFUNDS_DOT", "FED") == 0
        mp.setattr(
            fred_treasury_yield,
            "fetch_with_retry",
            lambda *a, **kw: _ret({"observations": [{"date": "", "value": "4.5"}]}),
        )
        assert await fred_neg._fetch_interest_rate("FEDFUNDS_NODATE", "FED") == 0
        mp.setattr(
            fred_treasury_yield,
            "fetch_with_retry",
            lambda *a, **kw: _ret({"observations": [{"date": "2026-11-18", "value": "bad"}]}),
        )
        assert await fred_neg._fetch_interest_rate("FEDFUNDS_BAD", "FED") == 0

        # Prefetch timeout + gather exception + per-series rollback (close unawaited coros cleanly!)
        async def _gather_close_timeout(*coros, **kw):
            for c in coros:
                c.close()
            raise asyncio.TimeoutError("fred gather to")

        with monkeypatch.context() as mp2:
            mp2.setattr(fred_treasury_yield.asyncio, "gather", _gather_close_timeout)
            mp2.setattr(fred, "_fetch_macro_metric", lambda *a: (_ for _ in ()).throw(RuntimeError("save err")))
            mp2.setattr(db_session, "rollback", lambda: (_ for _ in ()).throw(RuntimeError("fred rb err")))
            mp2.setattr(fred_treasury_yield, "fetch_with_retry", lambda *a, **kw: _ret({"observations": []}))
            await fred.fetch_all()

        mp.setattr(fred, "_call_fred", lambda *a, **kw: (_ for _ in ()).throw(RuntimeError("preload boom")))
        await fred.fetch_all()

    # __main__ & _test() coverage (win32 + linux branch 481)
    with monkeypatch.context() as mp:

        @contextlib.asynccontextmanager
        async def _fred_main_sess():
            yield db_session

        mp.setattr("dotenv.load_dotenv", lambda *a, **kw: True)
        mp.setattr("monika.infrastructure.database.db.init_db", lambda: _ret(None))
        mp.setattr(
            "monika.core.config.settings.load_settings", lambda: {"data_sources": {"fred": {"series": {"x": "DGS10"}}}}
        )
        mp.setattr("monika.infrastructure.database.db.get_session", _fred_main_sess)
        mp.setattr(
            "monika.infrastructure.network.http_client_factory.HttpClientFactory.get_instance",
            lambda: SimpleNamespace(get_public_session=lambda: _ret(object())),
        )
        mp.setattr(fred_treasury_yield, "fetch_with_retry", lambda *a, **kw: _ret({"observations": []}))
        assert fred_treasury_yield.__file__ is not None
        fred_th = threading.Thread(target=lambda: runpy.run_path(fred_treasury_yield.__file__, run_name="__main__"))
        fred_th.start()
        fred_th.join(timeout=10.0)
        mp.setattr(sys, "platform", "linux")
        fred_th2 = threading.Thread(target=lambda: runpy.run_path(fred_treasury_yield.__file__, run_name="__main__"))
        fred_th2.start()
        fred_th2.join(timeout=10.0)

    # 2. SovereignYieldSpreads
    try:
        # Sync chart helper
        class _YcClient:
            def __init__(self, code: int, payload: bytes | Exception) -> None:
                self._c = code
                self._p = payload

            def __enter__(self) -> _YcClient:
                return self

            def __exit__(self, *a: object) -> None:
                return None

            def get(self, url: str, headers: dict | None = None) -> object:
                if isinstance(self._p, Exception):
                    raise self._p
                return SimpleNamespace(status_code=self._c, content=self._p)

        with monkeypatch.context() as mp:
            good_yc = json.dumps(
                {"chart": {"result": [{"meta": {"regularMarketPrice": 4.25, "chartPreviousClose": 4.20}}]}}
            ).encode("utf-8")
            mp.setattr(
                "monika.infrastructure.data_ingestion.sources._yahoo_chart.fetch_public_url_sync",
                lambda *a, **kw: (200, "application/json", good_yc),
            )
            assert sovereign_yield_spreads.SovereignYieldSpreads._fetch_yahoo_chart_sync("^TNX") == (4.25, 4.20)
            mp.setattr(
                "monika.infrastructure.data_ingestion.sources._yahoo_chart.fetch_public_url_sync",
                lambda *a, **kw: (200, "application/json", json.dumps({"chart": {"result": []}}).encode("utf-8")),
            )
            assert sovereign_yield_spreads.SovereignYieldSpreads._fetch_yahoo_chart_sync("^TNX") is None
            mp.setattr(
                "monika.infrastructure.data_ingestion.sources._yahoo_chart.fetch_public_url_sync",
                lambda *a, **kw: (
                    200,
                    "application/json",
                    json.dumps({"chart": {"result": [{"meta": {}}]}}).encode("utf-8"),
                ),
            )
            assert sovereign_yield_spreads.SovereignYieldSpreads._fetch_yahoo_chart_sync("^TNX") is None
            mp.setattr(
                "monika.infrastructure.data_ingestion.sources._yahoo_chart.fetch_public_url_sync",
                lambda *a, **kw: (500, "text/plain", b""),
            )
            assert sovereign_yield_spreads.SovereignYieldSpreads._fetch_yahoo_chart_sync("^TNX") is None
            mp.setattr(
                "monika.infrastructure.data_ingestion.sources._yahoo_chart.fetch_public_url_sync",
                lambda *a, **kw: (_ for _ in ()).throw(RuntimeError("yc err")),
            )
            assert sovereign_yield_spreads.SovereignYieldSpreads._fetch_yahoo_chart_sync("^TNX") is None

            # Async chart helper
            mp.setattr(
                sovereign_yield_spreads,
                "fetch_with_retry",
                lambda *a, **kw: _ret({"chart": {"result": [{"meta": {"regularMarketPrice": 4.30}}]}}),
            )
            assert await sovereign_yield_spreads.SovereignYieldSpreads._fetch_yahoo_chart_async("^TNX") == (4.30, 4.30)
            mp.setattr(sovereign_yield_spreads, "fetch_with_retry", lambda *a, **kw: _ret(None))
            assert await sovereign_yield_spreads.SovereignYieldSpreads._fetch_yahoo_chart_async("^TNX") is None
            mp.setattr(sovereign_yield_spreads, "fetch_with_retry", lambda *a, **kw: _ret({"chart": {"result": []}}))
            assert await sovereign_yield_spreads.SovereignYieldSpreads._fetch_yahoo_chart_async("^TNX") is None
            mp.setattr(
                sovereign_yield_spreads,
                "fetch_with_retry",
                lambda *a, **kw: _ret({"chart": {"result": [{"meta": {}}]}}),
            )
            assert await sovereign_yield_spreads.SovereignYieldSpreads._fetch_yahoo_chart_async("^TNX") is None
            mp.setattr(
                sovereign_yield_spreads,
                "fetch_with_retry",
                lambda *a, **kw: (_ for _ in ()).throw(RuntimeError("async yc")),
            )
            assert await sovereign_yield_spreads.SovereignYieldSpreads._fetch_yahoo_chart_async("^TNX") is None
            from monika.infrastructure.data_ingestion.sources._yahoo_chart import fetch_yahoo_latest_close

            assert (
                await fetch_yahoo_latest_close(
                    "^TNX",
                    fetch_fn=lambda *a, **kw: _ret({"chart": {"result": [{"meta": {"regularMarketPrice": 4.33}}]}}),
                )
            ) == 4.33

        # get_spreads_sync inside active loop -> fail closed
        assert sovereign_yield_spreads.SovereignYieldSpreads.get_spreads_sync()["status"] == "error"

        # DB fallback: clear existing yields -> US_10Y unavailable -> error
        from sqlalchemy import delete as sa_del_ys

        await db_session.execute(sa_del_ys(TreasuryYield))
        await db_session.execute(sa_del_ys(BondYieldData))
        await db_session.flush()
        clock.set_simulated_now(datetime(2026, 11, 20, 12, 0, tzinfo=UTC))
        assert (await sovereign_yield_spreads.SovereignYieldSpreads.get_spreads(db_session))["status"] == "error"

        # US_10Y present, DE/JP/UK/AU all absent -> hits 260->281, 282->303, 304->325, 326->346
        db_session.add_all(
            [
                TreasuryYield(tenor="10Y", yield_percent=4.35, date=datetime(2026, 11, 20, tzinfo=UTC)),
                TreasuryYield(tenor="10Y", yield_percent=4.20, date=datetime(2026, 11, 19, tzinfo=UTC)),
            ]
        )
        await db_session.flush()
        sp_us_only = await sovereign_yield_spreads.SovereignYieldSpreads.get_spreads(db_session)
        assert sp_us_only["us_10y_yield"] == 4.35 and sp_us_only["spreads"] == {}

        # Add DE/JP/UK/AU BondYieldData
        db_session.add_all(
            [
                BondYieldData(country_tenor="DE_10Y", yield_percent=2.30, date=datetime(2026, 11, 20, tzinfo=UTC)),
                BondYieldData(country_tenor="JP_10Y", yield_percent=0.95, date=datetime(2026, 11, 20, tzinfo=UTC)),
                BondYieldData(country_tenor="UK_10Y", yield_percent=4.45, date=datetime(2026, 11, 20, tzinfo=UTC)),
                BondYieldData(country_tenor="AU_10Y", yield_percent=4.15, date=datetime(2026, 11, 20, tzinfo=UTC)),
            ]
        )
        await db_session.flush()
        sp_res = await sovereign_yield_spreads.SovereignYieldSpreads.get_spreads(db_session)
        assert sp_res["us_10y_yield"] == 4.35 and len(sp_res["spreads"]) == 4

        # Exercise BULLISH / BEARISH / NEUTRAL directions + live Yahoo None failover to DB (239->242) + on-demand empty/populated
        clock.reset_to_system_time()
        with monkeypatch.context() as mp:
            mp.setattr(
                sovereign_yield_spreads.SovereignYieldSpreads,
                "_fetch_yahoo_chart_async",
                classmethod(lambda cls, t: _ret(None)),
            )
            sp_db_failover = await sovereign_yield_spreads.SovereignYieldSpreads.get_spreads(db_session)
            assert sp_db_failover["us_10y_yield"] == 4.35

            mp.setattr(
                sovereign_yield_spreads.SovereignYieldSpreads,
                "_fetch_yahoo_chart_async",
                classmethod(lambda cls, t: _ret((4.10, 4.30))),
            )
            sp_down = await sovereign_yield_spreads.SovereignYieldSpreads.get_spreads(db_session)
            assert sp_down["spreads"]["EURUSD"]["bias"] == "EURUSD_BULLISH"

            # Neutral: same curr and prev
            db_session.add_all(
                [
                    BondYieldData(country_tenor="DE_10Y", yield_percent=2.30, date=datetime(2026, 11, 21, tzinfo=UTC)),
                    BondYieldData(country_tenor="JP_10Y", yield_percent=0.95, date=datetime(2026, 11, 21, tzinfo=UTC)),
                    BondYieldData(country_tenor="UK_10Y", yield_percent=4.45, date=datetime(2026, 11, 21, tzinfo=UTC)),
                    BondYieldData(country_tenor="AU_10Y", yield_percent=4.15, date=datetime(2026, 11, 21, tzinfo=UTC)),
                ]
            )
            await db_session.flush()
            mp.setattr(
                sovereign_yield_spreads.SovereignYieldSpreads,
                "_fetch_yahoo_chart_async",
                classmethod(lambda cls, t: _ret((4.20, 4.20))),
            )
            sp_neut = await sovereign_yield_spreads.SovereignYieldSpreads.get_spreads(db_session)
            assert sp_neut["spreads"]["EURUSD"]["bias"] == "EURUSD_NEUTRAL"

            # On-demand foreign populate + still empty (165->172) + failure + session=None + outer exception
            mp.setattr(
                "monika.infrastructure.data_ingestion.sources.bond_yields_fetcher.BondYieldFetcher.fetch",
                lambda self, **kw: (
                    db_session.add(
                        BondYieldData(
                            country_tenor="FR_10Y", yield_percent=3.0, date=datetime(2026, 11, 20, tzinfo=UTC)
                        )
                    ),
                    _ret({}),
                )[1],
            )
            assert await sovereign_yield_spreads.SovereignYieldSpreads._fetch_db_fallback("FR_10Y", db_session) == (
                3.0,
                3.0,
            )
            mp.setattr(
                "monika.infrastructure.data_ingestion.sources.bond_yields_fetcher.BondYieldFetcher.fetch",
                lambda self, **kw: _ret({}),
            )
            assert await sovereign_yield_spreads.SovereignYieldSpreads._fetch_db_fallback("NZ_10Y", db_session) is None

            mp.setattr(
                "monika.infrastructure.data_ingestion.sources.bond_yields_fetcher.BondYieldFetcher.fetch",
                lambda self, **kw: (_ for _ in ()).throw(RuntimeError("ondemand err")),
            )
            assert await sovereign_yield_spreads.SovereignYieldSpreads._fetch_db_fallback("ZZ_10Y", db_session) is None

            @contextlib.asynccontextmanager
            async def _ys_sess():
                yield db_session

            mp.setattr("monika.infrastructure.database.db.get_session", _ys_sess)
            assert await sovereign_yield_spreads.SovereignYieldSpreads._fetch_db_fallback("DE_10Y") == (2.30, 2.30)

            # get_spreads_sync from worker thread (no running loop)
            out_sync: list[dict] = []
            th = threading.Thread(
                target=lambda: out_sync.append(sovereign_yield_spreads.SovereignYieldSpreads.get_spreads_sync())
            )
            th.start()
            th.join(timeout=5.0)
            assert "us_10y_yield" in out_sync[0]

            mp.setattr(
                "monika.infrastructure.database.db.get_session", lambda: (_ for _ in ()).throw(RuntimeError("db down"))
            )
            assert await sovereign_yield_spreads.SovereignYieldSpreads._fetch_db_fallback("DE_10Y") is None
    finally:
        clock.reset_to_system_time()
