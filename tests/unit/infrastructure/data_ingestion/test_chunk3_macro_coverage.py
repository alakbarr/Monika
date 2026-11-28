"""Full-coverage unit tests for Chunk 3 of infrastructure/data_ingestion (scrapers/macro/**)."""

from __future__ import annotations

import asyncio
import json
import sys
import threading
from datetime import UTC, datetime, timedelta
from pathlib import Path
from types import SimpleNamespace

import pandas as pd
import pytest
from DrissionPage.errors import ContextLostError

from monika.infrastructure.data_ingestion.scrapers import base_scraper
from monika.infrastructure.data_ingestion.scrapers.macro import (
    bank_indonesia,
    central_bank_doc_scraper,
    cme_fedwatch,
    generic_gov_stats_fetcher,
    macro_trigger_router,
)
from monika.infrastructure.database.models import (
    CentralBankDocument,
    EconomicReportDecomposition,
    InterestRate,
    MacroLiquidityCreditMetric,
    SystemConfig,
)


class _MacroAsyncResp:
    def __init__(self, status: int, payload: object = None, exc: Exception | None = None) -> None:
        self.status = status
        self._payload = payload
        self._exc = exc

    async def __aenter__(self) -> _MacroAsyncResp:
        if self._exc is not None:
            raise self._exc
        return self

    async def __aexit__(self, *a: object) -> None:
        return None

    async def json(self, content_type: str | None = None) -> object:
        return self._payload


class _MacroHttpSess:
    def __init__(self, mapping: dict[str, list[object]] | None = None, default_seq: list[object] | None = None) -> None:
        self.mapping = mapping or {}
        self.default_seq = list(default_seq or [])

    def get(self, url: str, **kwargs: object) -> _MacroAsyncResp:
        for key, seq in self.mapping.items():
            if key in url and seq:
                item = seq.pop(0)
                if isinstance(item, Exception):
                    return _MacroAsyncResp(500, exc=item)
                return item if isinstance(item, _MacroAsyncResp) else _MacroAsyncResp(200, item)
        if self.default_seq:
            item = self.default_seq.pop(0)
            if isinstance(item, Exception):
                return _MacroAsyncResp(500, exc=item)
            return item if isinstance(item, _MacroAsyncResp) else _MacroAsyncResp(200, item)
        return _MacroAsyncResp(404, {})


class _FedWait:
    def __init__(self, result: bool = True, exc: Exception | None = None) -> None:
        self.result = result
        self.exc = exc

    def ele_displayed(self, selector: str, timeout: float = 10.0) -> bool:
        if self.exc is not None:
            raise self.exc
        return self.result


class _FedTab:
    def __init__(self, text: str = "18 Dec 2026", click_exc: Exception | None = None) -> None:
        self.text = text
        self.click_exc = click_exc

    def click(self, by_js: bool = False) -> None:
        if self.click_exc is not None:
            raise self.click_exc


class _FedFrame:
    def __init__(self) -> None:
        self.html = ""
        self.ele_map: dict[str, object] = {}
        self.ele_seq: dict[str, list[object]] = {}
        self.prm_seq: list[object] = []

    def ele(self, selector: str, timeout: float = 1.5) -> object:
        for key, seq in self.ele_seq.items():
            if key in selector and seq:
                nxt = seq.pop(0)
                if isinstance(nxt, Exception):
                    raise nxt
                return nxt
        return self.ele_map.get(selector)

    def run_js(self, script: str, *args: object) -> object:
        if self.prm_seq:
            nxt = self.prm_seq.pop(0)
            if isinstance(nxt, Exception):
                raise nxt
            return nxt
        return False


class _FedPage:
    def __init__(self) -> None:
        self.process_id = None
        self.wait = _FedWait()
        self.frames: list[object] = []
        self.ele_map: dict[str, object] = {}
        self.ele_raises = False
        self.run_js_raises = False
        self.get_raises = False

    def get(self, url: str, timeout: float = 10.0) -> None:
        if self.get_raises:
            raise RuntimeError("page get failed")

    def ele(self, selector: str, timeout: float = 1.0) -> object:
        if self.ele_raises:
            raise RuntimeError("ele failed")
        return self.ele_map.get(selector)

    def get_frame(self, selector: str) -> object:
        if self.frames:
            nxt = self.frames.pop(0)
            if isinstance(nxt, Exception):
                raise nxt
            return nxt
        return None

    def run_js(self, script: str, *args: object) -> object:
        if self.run_js_raises:
            raise RuntimeError("run_js failed")
        return None

    def quit(self, *a: object, **kw: object) -> None:
        return None


class _FakeChromeOpts:
    def set_local_port(self, p: int) -> None:
        return None

    def set_browser_path(self, p: str) -> None:
        return None

    def set_user_data_path(self, p: str) -> None:
        return None

    def set_pref(self, k: str, v: object) -> None:
        return None

    def set_timeouts(self, **kw: object) -> None:
        return None

    def set_load_mode(self, m: str) -> None:
        return None

    def no_imgs(self, flag: bool) -> None:
        return None

    def headless(self, flag: bool) -> None:
        return None

    def set_user_agent(self, ua: str) -> None:
        return None

    def set_argument(self, arg: str) -> None:
        return None


@pytest.mark.asyncio
async def test_bank_indonesia_full_coverage(monkeypatch: pytest.MonkeyPatch) -> None:
    bi = bank_indonesia.BankIndonesiaFetcher()

    # 1. Table row hit + out-of-range ignore + indicator card fallback + regex proximity fallback
    async def _ret_table(url: str, **kw: object) -> str:
        return "<table><tr><td>BI-Rate</td><td>1.00%</td></tr><tr><td>BI-Rate</td><td>6,00%</td></tr></table>"

    monkeypatch.setattr(bank_indonesia, "fetch_with_retry", _ret_table)
    r_tbl = await bi.fetch_bi_rate()
    assert r_tbl["status"] == "success" and r_tbl["rate_pct"] == 6.0

    async def _ret_card(url: str, **kw: object) -> str:
        return '<div class="bi-rate">5.75%</div>'

    monkeypatch.setattr(bank_indonesia, "fetch_with_retry", _ret_card)
    r_card = await bi.fetch_bi_rate()
    assert r_card["rate_pct"] == 5.75

    async def _ret_none(url: str, **kw: object) -> str | None:
        return None

    async def _ret_nomatch(url: str, **kw: object) -> str:
        return (
            "<table></table>"
            "<table><tr><td>NoKeyword 5.5%</td></tr><tr><td>BI-Rate no pct</td></tr></table>"
            '<div class="bi-rate">no pct</div><div class="bi-rate">1.0%</div>'
            "<p>Suku Bunga 1.0%</p>"
        )

    async def _ret_regex(url: str, **kw: object) -> str:
        return "<p>Suku Bunga Acuan berada pada level 5.50%</p>"

    monkeypatch.setattr(bank_indonesia, "fetch_with_retry", _ret_regex)
    r_rx = await bi.fetch_bi_rate()
    assert r_rx["rate_pct"] == 5.5

    class _FakeWS:
        def __init__(self, mode: str) -> None:
            self.mode = mode

        async def search(self, query: str, max_results: int = 3) -> dict:
            if self.mode == "err":
                raise RuntimeError("ws err")
            if self.mode == "miss":
                return {
                    "results": [
                        {"snippet": "no pct", "title": "t", "url": "u"},
                        {"snippet": "1.0%", "title": "t", "url": "u2"},
                    ]
                }
            return {"results": [{"content": "BI rate at 6.25%", "title": "BI", "url": "https://bi.go.id"}]}

    with monkeypatch.context() as mp:
        mp.setattr(
            "monika.infrastructure.data_ingestion.sources.web_search.WebSearchService.get_instance",
            lambda *_a: _FakeWS("miss"),
        )
        mp.setattr(bank_indonesia, "fetch_with_retry", _ret_none)
        assert (await bi.fetch_bi_rate())["status"] == "unavailable"
        mp.setattr(bank_indonesia, "fetch_with_retry", _ret_nomatch)
        assert (await bi.fetch_bi_rate())["status"] == "unavailable"

    # Direct raise -> web search fallback success -> web search fail -> unavailable
    async def _ret_raise(url: str, **kw: object) -> str:
        raise RuntimeError("bi down")

    # Direct parser helpers + JISDOR Tier 2 Yahoo Chart fallback
    assert bank_indonesia._extract_bi_rate_from_html("") is None
    assert bank_indonesia._extract_bi_rate_from_html("\x00BI-Rate 6.25%") == 6.25
    assert bank_indonesia._extract_bi_rate_from_html("<table><tr><td>BI-Rate</td><td>6.25%</td></tr></table>") == 6.25
    assert (
        bank_indonesia._extract_bi_rate_from_html('<div class="bi-rate">1.0%</div><div class="bi-rate">5.8%</div>')
        == 5.8
    )

    async def _ret_yahoo_jisdor(url: str, **kw: object) -> object:
        if "finance.yahoo.com" in url:
            return {"chart": {"result": [{"timestamp": [1700000000], "indicators": {"quote": [{"close": [15975.5]}]}}]}}
        return None

    monkeypatch.setattr(bank_indonesia, "fetch_with_retry", _ret_yahoo_jisdor)
    rj_t2 = await bi.fetch_jisdor_rate()
    assert rj_t2["status"] == "fallback_success" and rj_t2["rate"] == 15975.5

    async def _ret_yahoo_jisdor_err(*a: object, **kw: object) -> object:
        raise RuntimeError("yahoo down")

    with monkeypatch.context() as mp:
        mp.setattr(bank_indonesia, "fetch_with_retry", _ret_none)
        mp.setattr(bank_indonesia, "fetch_yahoo_latest_close", _ret_yahoo_jisdor_err)
        monkeypatch.setitem(
            sys.modules,
            "yfinance",
            SimpleNamespace(Ticker=lambda sym: SimpleNamespace(history=lambda **kw: pd.DataFrame())),
        )
        assert (await bi.fetch_jisdor_rate())["status"] == "unavailable"

    monkeypatch.setattr(bank_indonesia, "fetch_with_retry", _ret_raise)

    with monkeypatch.context() as mp:
        mp.setattr(
            "monika.infrastructure.data_ingestion.sources.web_search.WebSearchService.get_instance",
            lambda *_a: _FakeWS("ok"),
        )
        fb = await bi.fetch_bi_rate()
        assert fb["status"] == "fallback_success" and fb["rate_pct"] == 6.25

        with monkeypatch.context() as mp_cls:
            mp_cls.setattr(
                "monika.infrastructure.data_ingestion.sources.web_search.WebSearchService",
                lambda: _FakeWS("ok"),
            )
            fb_cls = await bi.fetch_bi_rate()
            assert fb_cls["status"] == "fallback_success" and fb_cls["rate_pct"] == 6.25

        mp.setattr(
            "monika.infrastructure.data_ingestion.sources.web_search.WebSearchService.get_instance",
            lambda *_a: _FakeWS("miss"),
        )
        assert (await bi.fetch_bi_rate())["status"] == "unavailable"

        mp.setattr(
            "monika.infrastructure.data_ingestion.sources.web_search.WebSearchService.get_instance",
            lambda *_a: _FakeWS("err"),
        )
        assert (await bi.fetch_bi_rate())["status"] == "unavailable"

    # 2. JISDOR: HTML match, None/non-match -> yfinance ok / empty / raise -> unavailable
    async def _ret_jisdor(url: str, **kw: object) -> str:
        return "<div>Kurs JISDOR: 15,850 IDR</div>"

    monkeypatch.setattr(bank_indonesia, "fetch_with_retry", _ret_jisdor)
    rj = await bi.fetch_jisdor_rate()
    assert rj["status"] == "success" and rj["rate"] == 15850.0

    monkeypatch.setitem(
        sys.modules,
        "yfinance",
        SimpleNamespace(Ticker=lambda sym: SimpleNamespace(history=lambda **kw: pd.DataFrame())),
    )
    monkeypatch.setattr(bank_indonesia, "fetch_with_retry", _ret_none)
    assert (await bi.fetch_jisdor_rate())["status"] == "unavailable"
    monkeypatch.setattr(bank_indonesia, "fetch_with_retry", _ret_nomatch)
    assert (await bi.fetch_jisdor_rate())["status"] == "unavailable"

    monkeypatch.setattr(bank_indonesia, "fetch_with_retry", _ret_raise)
    monkeypatch.setitem(
        sys.modules,
        "yfinance",
        SimpleNamespace(Ticker=lambda sym: SimpleNamespace(history=lambda **kw: pd.DataFrame({"Close": [15910.25]}))),
    )
    rj_yf = await bi.fetch_jisdor_rate()
    assert rj_yf["status"] == "fallback_success" and rj_yf["rate"] == 15910.25

    monkeypatch.setitem(
        sys.modules,
        "yfinance",
        SimpleNamespace(Ticker=lambda sym: SimpleNamespace(history=lambda **kw: pd.DataFrame())),
    )
    assert (await bi.fetch_jisdor_rate())["status"] == "unavailable"

    monkeypatch.setitem(
        sys.modules,
        "yfinance",
        SimpleNamespace(Ticker=lambda sym: (_ for _ in ()).throw(RuntimeError("yf down"))),
    )
    assert (await bi.fetch_jisdor_rate())["status"] == "unavailable"


@pytest.mark.asyncio
async def test_generic_gov_stats_and_macro_router_full_coverage(db_session, monkeypatch: pytest.MonkeyPatch) -> None:
    # 1. GenericGovStatsFetcher
    gov = generic_gov_stats_fetcher.GenericGovStatsFetcher(db_session)
    assert await gov.fetch_and_store_report("UNSUPPORTED") == []

    monkeypatch.setenv("FRED_API_KEY", "")
    assert await gov.fetch_and_store_report("CPI", period="2026-11") == []

    # Fake HTTP session returning v0, v1=0.0 once (zero div safety) then normal observations across CPI/NFP/PCE/PPI/JOLTS
    monkeypatch.setenv("FRED_API_KEY", "test-fred-key")

    class _GovResp:
        def __init__(self, status: int, obs: list[dict], exc: Exception | None = None) -> None:
            self.status = status
            self.obs = obs
            self.exc = exc

        async def __aenter__(self) -> _GovResp:
            if self.exc is not None:
                raise self.exc
            return self

        async def __aexit__(self, *a: object) -> None:
            return None

        async def json(self) -> dict:
            return {"observations": self.obs}

    class _GovSess:
        def __init__(self, series_obs: dict[str, list[dict]], raise_series: set[str] | None = None) -> None:
            self.series_obs = series_obs
            self.raise_series = raise_series or set()

        def get(self, url: str, **kw: object) -> _GovResp:
            for sid in self.raise_series:
                if sid in url:
                    return _GovResp(500, [], exc=RuntimeError("req err"))
            for sid, obs in self.series_obs.items():
                if sid in url:
                    return _GovResp(200, obs)
            return _GovResp(404, [])

    obs_map = {
        "CPIAUCSL": [{"value": "315.0", "date": "2026-11-01"}, {"value": "0.0", "date": "2026-10-01"}],
        "CPILFESL": [{"value": "320.0", "date": "2026-11-01"}, {"value": "318.0", "date": "2026-10-01"}],
        "PAYEMS": [{"value": "159200", "date": "2026-11-01"}, {"value": "159000", "date": "2026-10-01"}],
        "USPRIV": [{"value": "135200", "date": "2026-11-01"}, {"value": "135000", "date": "2026-10-01"}],
        "USGOVT": [{"value": "24000", "date": "2026-11-01"}],
        "LNS12000000": [{"value": "161000", "date": "2026-11-01"}, {"value": "160900", "date": "2026-10-01"}],
        "UNRATE": [{"value": "4.2", "date": "2026-11-01"}],
        "PCEPI": [{"value": "125.0", "date": "2026-11-01"}, {"value": "0.0", "date": "2026-10-01"}],
        "PCEPILFE": [{"value": "126.0", "date": "2026-11-01"}, {"value": "125.5", "date": "2026-10-01"}],
        "PPIFIS": [{"value": "145.0", "date": "2026-11-01"}, {"value": "144.5", "date": "2026-10-01"}],
        "JTSJOL": [{"value": "7600", "date": "2026-11-01"}, {"value": "7500", "date": "2026-10-01"}],
    }
    gov_sess = _GovSess(obs_map, raise_series={"CUSR0000SEHA"})
    with monkeypatch.context() as mp:
        mp.setattr(
            "monika.infrastructure.network.http_client_factory.HttpClientFactory.get_instance",
            lambda: SimpleNamespace(get_public_session=lambda: _async_ret(gov_sess)),
        )
        assert len(await gov.fetch_and_store_report("CPI", period="2026-11")) == 2
        # Add UNRATE manually via direct NFP helper branch + PCE + PPI + JOLTS
        assert len(await gov.fetch_and_store_report("PCE", period="2026-11")) == 2
        assert len(await gov.fetch_and_store_report("PPI", period="2026-11")) == 1
        assert len(await gov.fetch_and_store_report("JOLTS", period="2026-11")) == 1
        nfp_recs = await gov.fetch_and_store_report("NFP", period="2026-11")
        assert len(nfp_recs) == 2

    # Cover U-3 Unemployment Rate + PCE v1==0 + unknown rtype + HttpClientFactory outer error (326-327)
    _, _, prev_u, mom_u, _, _ = gov._calculate_subcomponent_values(
        "NFP",
        "U-3 Unemployment Rate",
        "headline",
        "UNRATE",
        {"UNRATE": {"latest_val": 4.2, "prev_val": 4.1}},
    )
    assert prev_u == 4.1 and mom_u == 0.1
    assert (
        gov._calculate_subcomponent_values("PCE", "Core", "core", "S", {"S": {"latest_val": 100.0, "prev_val": 0.0}})[0]
        == 0.0
    )
    assert (
        gov._calculate_subcomponent_values("PCE", "Core", "core", "S", {"S": {"latest_val": 101.0, "prev_val": 100.0}})[
            0
        ]
        == 1.0
    )
    assert (
        gov._calculate_subcomponent_values("OTHER", "X", "y", "S", {"S": {"latest_val": 1.0, "prev_val": 1.0}})[0]
        is None
    )

    with monkeypatch.context() as mp:
        mp.setattr(
            "monika.infrastructure.network.http_client_factory.HttpClientFactory.get_instance",
            lambda: (_ for _ in ()).throw(RuntimeError("pool broken")),
        )
        assert await gov._fetch_live_fred_series([{"series_id": "CPIAUCSL"}]) == {}

    # 2. MacroTriggerRouter
    monkeypatch.setenv("FRED_API_KEY", "")
    router = macro_trigger_router.MacroTriggerRouter(db_session)

    # Empty period triggers gov_fetcher / survey_fetcher / unsupported
    assert await router.ensure_report_available("CPI", period="2099-01") == []
    assert await router.ensure_report_available("ISM_MANUFACTURING", period="2099-01") == []
    assert await router.ensure_report_available("UNKNOWN_REP", period="2099-01") == []
    # Populated period (from 2026-11 CPI above) returns [] immediately (67-69)
    assert await router.ensure_report_available("CPI", period="2026-11") == []

    # Central bank docs & liquidity JIT paths
    with monkeypatch.context() as mp:
        mp.setattr(central_bank_doc_scraper, "fetch_with_retry", lambda *a, **kw: _async_ret(None))
        mp.setattr(
            "monika.infrastructure.network.http_client_factory.HttpClientFactory.get_instance",
            lambda: SimpleNamespace(get_public_session=lambda: _async_ret(_GovSess({}))),
        )
        assert (await router.ensure_cb_document_available("FED", "MINUTES"))["status"] == "failed"

        now_utc = datetime.now(UTC)
        db_session.add_all(
            [
                CentralBankDocument(
                    bank="FED",
                    doc_type="MINUTES",
                    meeting_date=now_utc - timedelta(days=i + 1),
                    title=f"Doc {i}",
                    source_url=f"https://federalreserve.gov/{i}",
                    full_text="text",
                    paragraphs_json="[]",
                    hawkish_dovish_score=0.0,
                    key_phrases_json="[]",
                    fetched_at=now_utc,
                )
                for i in range(2)
            ]
        )
        await db_session.flush()
        assert await router.ensure_cb_document_available("FED", "MINUTES") is None

        # Liquidity JIT empty -> populated
        liq_res = await router.ensure_liquidity_and_stress_available()
        assert liq_res["status"] == "ingested_jit"
        db_session.add(
            MacroLiquidityCreditMetric(
                metric_type="FED_NET_LIQUIDITY",
                country="US",
                record_date=now_utc,
                value=5800.0,
                unit="USD_BILLIONS",
            )
        )
        await db_session.flush()
        assert await router.ensure_liquidity_and_stress_available() == {}

        # All 9 calendar release hooks
        for title, expected in [
            ("US Consumer Price Index (CPI)", True),
            ("Non-Farm Payrolls", True),
            ("Core PCE Price Index", True),
            ("ISM Manufacturing PMI", True),
            ("FOMC Statement", True),
            ("ECB Interest Rate Decision", True),
            ("BOJ Interest Rate Decision", True),
            ("Meeting Minutes Release", True),
            ("Australian Retail Sales", False),
        ]:
            assert await router.on_calendar_event_released(title) is expected


async def _async_ret(val: object) -> object:
    return val


@pytest.mark.asyncio
async def test_central_bank_doc_scraper_full_coverage(db_session, monkeypatch: pytest.MonkeyPatch) -> None:
    cb = central_bank_doc_scraper.CentralBankDocScraper(db_session)
    assert central_bank_doc_scraper._normalize_meeting_date(datetime(2026, 11, 20, 15, 30)).tzinfo is not None

    # Raw HTML + raw text with hawkish/dovish scoring + upsert update on sqlite
    html_raw = (
        "<html><nav>Nav skip</nav><p>Inflation persistent and further firming expected while labor market tight remains vigilant.</p>"
        "<p>Disinflation and rate cuts could follow once downside risks emerge smoothly across quarters.</p></html>"
    )
    rec = await cb.fetch_and_store_document(
        bank="fed",
        doc_type="statement",
        meeting_date=datetime(2026, 11, 18, tzinfo=UTC),
        raw_text=html_raw,
    )
    assert rec["bank"] == "FED" and len(json.loads(rec["paragraphs_json"])) == 2
    # Neutral tone (total == 0) + plain text paragraphs
    rec_neutral = await cb.ingest_central_bank_document(
        bank="ECB",
        doc_type="MINUTES",
        meeting_date=datetime(2026, 11, 19, tzinfo=UTC),
        raw_text="First plain text paragraph well above forty characters without policy keywords.\n\nShort.",
    )
    assert rec_neutral["hawkish_dovish_score"] == 0.0

    # Other dialect fallback (520-533): use real db_session with monkeypatched dialect.name
    with monkeypatch.context() as mp:
        assert db_session.bind is not None
        mp.setattr(db_session.bind.dialect, "name", "other")
        await cb._persist_document_record(
            "BOJ",
            "STATEMENT",
            datetime(2026, 1, 1, tzinfo=UTC),
            "T",
            "u",
            ["Paragraph long enough to pass check easily."],
            0.1,
            [],
        )
        await cb._persist_document_record(
            "BOJ",
            "STATEMENT",
            datetime(2026, 1, 1, tzinfo=UTC),
            "T2",
            "u",
            ["Paragraph long enough to pass check easily."],
            0.2,
            [],
        )

    # Postgres SQL dialect compilation branch check (487-501)
    with monkeypatch.context() as mp:
        assert db_session.bind is not None
        mp.setattr(db_session.bind.dialect, "name", "postgresql")
        mp.setattr(db_session, "execute", lambda stmt: _async_ret(None))
        await cb._persist_document_record(
            "FED",
            "STATEMENT",
            datetime(2026, 2, 1, tzinfo=UTC),
            "T",
            "u",
            ["Paragraph"],
            0.0,
            [],
        )

    # Live scraping: FED (statement, minutes, bad href, missing links, empty doc, short paras), ECB (js skip, statement, ssrf block, text match), BOJ (2026 empty -> 2025 hit, nav filter, 6-digit & 8-digit dates)
    long_p = "The Committee decided to maintain the target range for the federal funds rate amid elevated inflation pressures and steady growth."
    with monkeypatch.context() as mp:
        mp.setattr(
            "monika.infrastructure.network.http_client_factory.HttpClientFactory.get_instance",
            lambda: SimpleNamespace(get_public_session=lambda: _async_ret(object())),
        )

        # 1. FED statement + bad date inside URL fallback + live success in fetch_and_store_document (103)
        async def _fed_stmt_fetch(url: str, **kw: object) -> str | None:
            if "fomccalendars" in url:
                return '<a href="/other.htm">Other</a><a href="/monetary20261107a.htm">Nov 7</a>'
            return f'<div id="article"><p>{long_p}</p></div>'

        mp.setattr(central_bank_doc_scraper, "fetch_with_retry", _fed_stmt_fetch)
        live_fed = await cb.fetch_and_store_document("FED", "STATEMENT")
        assert live_fed["bank"] == "FED"

        # FED minutes + None/no links/short paragraphs
        async def _fed_min_fetch(url: str, **kw: object) -> str | None:
            if "fomccalendars" in url:
                return '<a href="/unrelated.htm">Other</a><a href="/fomcminutes99999999.htm">Minutes</a>'
            return f'<div id="article"><p>{long_p}</p></div>'

        mp.setattr(central_bank_doc_scraper, "fetch_with_retry", _fed_min_fetch)
        assert (await cb.fetch_live_document("FED", "MINUTES")) is not None

        mp.setattr(
            central_bank_doc_scraper, "fetch_with_retry", lambda *a, **kw: _async_ret("<html><a>nohref</a></html>")
        )
        assert await cb.fetch_live_document("FED", "MINUTES") is None

        async def _fed_short_doc(url: str, **kw: object) -> str | None:
            return '<a href="/fomcminutes20260101.htm">M</a>' if "fomccalendars" in url else "<p>Short</p>"

        mp.setattr(central_bank_doc_scraper, "fetch_with_retry", _fed_short_doc)
        assert await cb.fetch_live_document("FED", "MINUTES") is None

        # 2. ECB statement + SSRF block + empty/short doc
        async def _ecb_fetch(url: str, **kw: object) -> str | None:
            if "index.en.html" in url:
                return '<a href="javascript:void(0)">js</a><a href="/press/pr/2026-11-01/monetary-policy-statement.html">ECB Statement</a>'
            return f"<main><p>{long_p} Eurozone headline inflation slowed.</p></main>"

        mp.setattr(central_bank_doc_scraper, "fetch_with_retry", _ecb_fetch)
        assert (await cb.fetch_live_document("ECB", "STATEMENT")) is not None

        async def _ecb_ssrf(url: str, **kw: object) -> str | None:
            return '<a href="http://127.0.0.1/monetary-policy-statement.html">Monetary policy statement</a>'

        mp.setattr(central_bank_doc_scraper, "fetch_with_retry", _ecb_ssrf)
        assert await cb.fetch_live_document("ECB", "STATEMENT") is None

        async def _ecb_text_match_short(url: str, **kw: object) -> str | None:
            if "index.en.html" in url:
                return '<a href="/press/stmt.html">Monetary policy statement</a>'
            return "<main><p>short</p></main>"

        mp.setattr(central_bank_doc_scraper, "fetch_with_retry", _ecb_text_match_short)
        assert await cb.fetch_live_document("ECB", "STATEMENT") is None

        # 3. BOJ statement: 2026 empty -> 2025 hit with 6-digit date & boilerplate skip (>35 chars!)
        async def _boj_fetch(url: str, **kw: object) -> str | None:
            if "mpr_2026" in url:
                return None
            if "mpr_2025/index.htm" in url:
                return '<a href="/en/mopo/mpmdeci/mpr_2025/state_251030.htm">Statement on Monetary Policy</a>'
            return f"<main>\nCopyright Bank of Japan all rights reserved worldwide for institutional access.\n{long_p} BoJ policy stance.</main>"

        mp.setattr(central_bank_doc_scraper, "fetch_with_retry", _boj_fetch)
        assert (await cb.fetch_live_document("BOJ", "STATEMENT")) is not None

        # Additional central_bank_doc_scraper edge branches (unsupported bank, FED abs url / doc None / no date, ECB none/bad date, BOJ no match / abs url / doc None / short / 8-digit / bad 6-digit / exc)
        assert await cb.fetch_live_document("RBA", "STATEMENT") is None

        async def _fed_abs_doc_none(url: str, **kw: object) -> str | None:
            return (
                '<a href="https://www.federalreserve.gov/monetary_nodate_a.htm">S</a>'
                if "fomccalendars" in url
                else None
            )

        mp.setattr(central_bank_doc_scraper, "fetch_with_retry", _fed_abs_doc_none)
        assert await cb.fetch_live_document("FED", "STATEMENT") is None

        async def _fed_abs_nodate(url: str, **kw: object) -> str | None:
            return (
                '<a href="https://www.federalreserve.gov/monetary_nodate_a.htm">S</a>'
                if "fomccalendars" in url
                else f"<p>{long_p}</p>"
            )

        mp.setattr(central_bank_doc_scraper, "fetch_with_retry", _fed_abs_nodate)
        assert (await cb.fetch_live_document("FED", "STATEMENT")) is not None

        # ECB: no link, abs + doc None, abs + bad date + no date
        mp.setattr(
            central_bank_doc_scraper,
            "fetch_with_retry",
            lambda *a, **kw: _async_ret('<html><a href="/other.html">other</a></html>'),
        )
        assert await cb.fetch_live_document("ECB", "STATEMENT") is None

        async def _ecb_abs_doc_none(url: str, **kw: object) -> str | None:
            return '<a href="https://www.ecb.europa.eu/press/is.html">S</a>' if "index.en.html" in url else None

        mp.setattr(central_bank_doc_scraper, "fetch_with_retry", _ecb_abs_doc_none)
        assert await cb.fetch_live_document("ECB", "STATEMENT") is None

        async def _ecb_abs_baddate(url: str, **kw: object) -> str | None:
            return (
                '<a href="https://www.ecb.europa.eu/press/99999999/is.html">S</a>'
                if "index.en.html" in url
                else f"<main><p>{long_p}</p></main>"
            )

        mp.setattr(central_bank_doc_scraper, "fetch_with_retry", _ecb_abs_baddate)
        assert (await cb.fetch_live_document("ECB", "STATEMENT")) is not None

        async def _ecb_abs_nodate(url: str, **kw: object) -> str | None:
            return (
                '<a href="https://www.ecb.europa.eu/press/nodate_is.html">S</a>'
                if "index.en.html" in url
                else f"<main><p>{long_p}</p></main>"
            )

        mp.setattr(central_bank_doc_scraper, "fetch_with_retry", _ecb_abs_nodate)
        assert (await cb.fetch_live_document("ECB", "STATEMENT")) is not None

        # BOJ: no matching link -> 2025 abs + 8-digit date, doc None, short doc, bad 6-digit & no-digit, exception in 2025 loop
        async def _boj_variants(url: str, **kw: object) -> str | None:
            if "mpr_2026" in url:
                return '<a href="/unrelated.pdf">PDF</a>'
            if "mpr_2025/index.htm" in url:
                return '<a href="https://www.boj.or.jp/en/mopo/state_20251030.htm">Statement on Monetary Policy</a>'
            return f"<main>{long_p}</main>"

        mp.setattr(central_bank_doc_scraper, "fetch_with_retry", _boj_variants)
        assert (await cb.fetch_live_document("BOJ", "STATEMENT")) is not None

        async def _boj_doc_none_then_short(url: str, **kw: object) -> str | None:
            if "mpr_2026/index.htm" in url:
                return '<a href="/en/mopo/state_latest.htm">Statement on Monetary Policy</a>'
            if "mpr_2026" in url or "state_latest" in url:
                return f"<main>{long_p}</main>" if "nodate_ok" in url else None
            if "mpr_2025/index.htm" in url:
                return '<a href="/en/mopo/state_999999.htm">Statement on Monetary Policy</a>'
            return "<main>too short</main>"

        mp.setattr(central_bank_doc_scraper, "fetch_with_retry", _boj_doc_none_then_short)
        assert await cb.fetch_live_document("BOJ", "STATEMENT") is None

        async def _boj_nodigits_and_exc(url: str, **kw: object) -> str | None:
            if "mpr_2026/index.htm" in url:
                return '<a href="/en/mopo/state_999999.htm">Statement on Monetary Policy</a>'
            if "state_999999" in url:
                return f"<main>{long_p}</main>"
            raise RuntimeError("2025 fail")

        mp.setattr(central_bank_doc_scraper, "fetch_with_retry", _boj_nodigits_and_exc)
        assert (await cb.fetch_live_document("BOJ", "STATEMENT")) is not None

        async def _boj_2026_none_2025_raise(url: str, **kw: object) -> str | None:
            if "mpr_2026" in url:
                return None
            raise RuntimeError("2025 loop fail")

        mp.setattr(central_bank_doc_scraper, "fetch_with_retry", _boj_2026_none_2025_raise)
        assert await cb.fetch_live_document("BOJ", "STATEMENT") is None

        async def _boj_nodate_save(url: str, **kw: object) -> str | None:
            if "mpr_2026/index.htm" in url:
                return '<a href="/en/mopo/state_latest.htm">Statement on Monetary Policy</a>'
            return f"<main>{long_p}</main>"

        mp.setattr(central_bank_doc_scraper, "fetch_with_retry", _boj_nodate_save)
        assert (await cb.fetch_live_document("BOJ", "STATEMENT")) is not None

        # Exception inside fetch_live_document + invalid/empty HTML fragment helpers + nested drop_tree
        mp.setattr(
            central_bank_doc_scraper,
            "fetch_with_retry",
            lambda *a, **kw: (_ for _ in ()).throw(RuntimeError("live err")),
        )
        assert await cb.fetch_live_document("FED", "STATEMENT") is None

        assert central_bank_doc_scraper._extract_fed_link("", "STATEMENT") is None
        assert central_bank_doc_scraper._extract_fed_paragraphs("") == []
        assert central_bank_doc_scraper._extract_ecb_link("") is None
        assert central_bank_doc_scraper._extract_ecb_paragraphs("") == []
        assert central_bank_doc_scraper._extract_boj_link("") is None
        assert central_bank_doc_scraper._extract_boj_paragraphs("") == []
        with monkeypatch.context() as mp_doc:
            mp_doc.setattr(
                central_bank_doc_scraper.lxml_html,
                "fromstring",
                lambda *_a, **_kw: (_ for _ in ()).throw(ValueError("bad doc")),
            )
            assert cb._extract_clean_paragraphs("<p>Bad html</p>") == []
        assert cb._extract_clean_paragraphs(f"<div><nav><header>Nav</header></nav><p>{long_p}</p></div>") == [long_p]

    # purge_synthetic_benchmark_documents (0 -> >0)
    assert await cb.purge_synthetic_benchmark_documents(db_session) == 0
    db_session.add(
        CentralBankDocument(
            bank="FED",
            doc_type="STATEMENT",
            meeting_date=datetime(2024, 5, 1, tzinfo=UTC),
            title="Synthetic Old",
            source_url="https://fake.local/1",
            full_text="Target range at 5-1/4 to 5-1/2 percent.",
            paragraphs_json="[]",
            hawkish_dovish_score=0.0,
            key_phrases_json="[]",
            fetched_at=datetime.now(UTC),
        )
    )
    await db_session.flush()
    assert await cb.purge_synthetic_benchmark_documents(db_session) == 1


@pytest.mark.asyncio
async def test_cme_fedwatch_full_coverage(db_session, monkeypatch: pytest.MonkeyPatch, tmp_path: Path) -> None:
    monkeypatch.setattr("monika.core.paths.DATA_DIR", tmp_path)
    monkeypatch.setattr(cme_fedwatch.time, "sleep", lambda s: None)
    monkeypatch.setenv("SCRAPER_ALLOW_GUI_FALLBACK", "false")

    assert cme_fedwatch._normalize_rate_pct(0.05) == pytest.approx(5.0)
    assert cme_fedwatch._normalize_rate_pct(525.0) == pytest.approx(5.25)
    assert cme_fedwatch._normalize_rate_pct(4.5) == pytest.approx(4.5)

    monkeypatch.setattr(base_scraper, "ChromiumOptions", _FakeChromeOpts)
    fed_page = _FedPage()
    monkeypatch.setattr(base_scraper, "ChromiumPage", lambda opts: fed_page)

    fw = cme_fedwatch.FedWatchScraper()
    t_empty = {"n": 0}

    def _fast_empty_time() -> float:
        t_empty["n"] += 1
        return 100.0 if t_empty["n"] == 1 else 200.0

    with monkeypatch.context() as mp:
        mp.setattr(cme_fedwatch.time, "time", _fast_empty_time)
        assert isinstance(fw.fetch_probabilities(), list)

    # _ensure_quikstrike_iframe: closed skip, accept btn click raise, run_js raise
    fw.page = None
    fw._ensure_quikstrike_iframe()
    fw.page = fed_page
    fed_page.ele_map['xpath://button[contains(@id, "onetrust-accept") or contains(@id, "accept-recommended")]'] = (
        _FedTab(click_exc=RuntimeError("cookie btn blocked"))
    )
    fed_page.run_js_raises = True
    fw._ensure_quikstrike_iframe()
    fed_page.run_js_raises = False

    # _locate_quikstrike_iframe: page=None, immediate hit, retry inject then timeout, headed fallback
    fw_nopage = cme_fedwatch.FedWatchScraper.__new__(cme_fedwatch.FedWatchScraper)
    fw_nopage.page = None
    assert fw_nopage._locate_quikstrike_iframe() is None

    frame_ok = _FedFrame()
    frame_ok.ele_map['xpath://a[contains(@id, "ctrl0_lbMeeting")] | //a[contains(@id, "ctrl0")]'] = _FedTab()
    frame_notab = _FedFrame()
    fed_page.frames = [None, frame_notab, RuntimeError("frame transient"), frame_ok]
    assert fw._locate_quikstrike_iframe(max_wait_seconds=10) is frame_ok

    # is_closed during headless wait (89) & during fetch_probabilities after returning iframe (306->310)
    fw_close_mid = cme_fedwatch.FedWatchScraper()
    close_mid_page = _FedPage()

    def _close_on_get_frame_none(sel: str) -> object:
        fw_close_mid.is_closed = True
        return None

    setattr(close_mid_page, "get_frame", _close_on_get_frame_none)
    fw_close_mid.page = close_mid_page
    assert fw_close_mid._locate_quikstrike_iframe(max_wait_seconds=10) is None
    fw_close_mid.is_closed = False

    def _close_on_get_frame_ok(sel: str) -> object:
        fw_close_mid.is_closed = True
        return frame_ok

    setattr(close_mid_page, "get_frame", _close_on_get_frame_ok)
    assert fw_close_mid.fetch_probabilities() == []
    fw_close_mid.close()

    # Headed fallback enabled: advance fake time past headless loop then succeed on headed fallback
    monkeypatch.setenv("SCRAPER_ALLOW_GUI_FALLBACK", "true")
    t_ticks = {"n": 0, "t": 115.0}

    def _adv_time() -> float:
        t_ticks["n"] += 1
        if t_ticks["n"] == 1:
            return 100.0
        t_ticks["t"] += 1.0
        return t_ticks["t"]

    headed_page = _FedPage()
    frame_headed = _FedFrame()
    frame_headed.ele_map['xpath://a[contains(@id, "lbMeeting")]'] = _FedTab()
    headed_page.frames = [None, frame_notab, RuntimeError("headed transient"), frame_headed]

    fw_fb = cme_fedwatch.FedWatchScraper()
    monkeypatch.setattr(base_scraper, "ChromiumPage", lambda opts: headed_page)
    with monkeypatch.context() as mp:
        mp.setattr(cme_fedwatch.time, "time", _adv_time)
        assert fw_fb._locate_quikstrike_iframe(max_wait_seconds=10) is frame_headed

    # Headed fallback: is_closed mid-headed loop (126) + _initialize_browser raises (139-140)
    fw_fb_cls = cme_fedwatch.FedWatchScraper()
    t_ticks_cls = {"n": 0, "t": 115.0}

    def _adv_cls() -> float:
        t_ticks_cls["n"] += 1
        if t_ticks_cls["n"] == 1:
            return 100.0
        t_ticks_cls["t"] += 1.0
        return t_ticks_cls["t"]

    headed_close_page = _FedPage()
    setattr(headed_close_page, "get_frame", lambda sel: setattr(fw_fb_cls, "is_closed", True) or None)
    fw_fb_cls.page = _FedPage()
    with monkeypatch.context() as mp:
        mp.setattr(cme_fedwatch.time, "time", _adv_cls)
        mp.setattr(base_scraper, "ChromiumPage", lambda opts: headed_close_page)
        assert fw_fb_cls._locate_quikstrike_iframe(max_wait_seconds=10) is None
    fw_fb_cls.close()

    # Also test headed fallback init returns None and _initialize_browser exception (115-116, 139-140)
    fw_fb_none = cme_fedwatch.FedWatchScraper()
    t_ticks2 = {"n": 0}

    def _fast_fail_time() -> float:
        t_ticks2["n"] += 1
        return 100.0 if t_ticks2["n"] == 1 else 200.0

    with monkeypatch.context() as mp:
        mp.setattr(cme_fedwatch.time, "time", _fast_fail_time)
        mp.setattr(base_scraper, "ChromiumPage", lambda opts: None)
        assert fw_fb_none._locate_quikstrike_iframe(max_wait_seconds=10) is None
        t_ticks2["n"] = 0
        fw_fb_exc = cme_fedwatch.FedWatchScraper()
        fw_fb_exc.page = _FedPage()
        mp.setattr(fw_fb_exc, "_initialize_browser", lambda h: (_ for _ in ()).throw(RuntimeError("no headed")))
        assert fw_fb_exc._locate_quikstrike_iframe(max_wait_seconds=10) is None
        fw_fb_exc.close()
    fw_fb.close()
    fw_fb_none.close()

    # Headed loop natural timeout expiry (124->142)
    fw_fb_to = cme_fedwatch.FedWatchScraper()
    t_to = {"n": 0, "t": 115.0}

    def _adv_to() -> float:
        t_to["n"] += 1
        if t_to["n"] == 1:
            return 100.0
        t_to["t"] += 20.0
        return t_to["t"]

    with monkeypatch.context() as mp:
        mp.setattr(cme_fedwatch.time, "time", _adv_to)
        mp.setattr(base_scraper, "ChromiumPage", lambda opts: _FedPage())
        assert fw_fb_to._locate_quikstrike_iframe(max_wait_seconds=10) is None
    fw_fb_to.close()

    monkeypatch.setenv("SCRAPER_ALLOW_GUI_FALLBACK", "false")
    monkeypatch.setattr(base_scraper, "ChromiumPage", lambda opts: fed_page)

    # _wait_for_quikstrike_settled: in_prm exception then False, while timeout expiry (151->exit), plus is_closed break
    frame_ok.prm_seq = [RuntimeError("prm err"), True, False]
    fw._wait_for_quikstrike_settled(frame_ok, timeout=2.0)
    frame_ok.prm_seq = [True, True, True]
    t_prm = {"t": 10.0}
    with monkeypatch.context() as mp:
        mp.setattr(cme_fedwatch.time, "time", lambda: t_prm.__setitem__("t", t_prm["t"] + 1.5) or t_prm["t"])
        fw._wait_for_quikstrike_settled(frame_ok, timeout=2.0)
    fw_closed = cme_fedwatch.FedWatchScraper()
    fw_closed.is_closed = True
    fw_closed._wait_for_quikstrike_settled(frame_ok, timeout=2.0)

    # _find_probability_table strategies 1..5 & empty
    assert fw._find_probability_table(cme_fedwatch.BeautifulSoup("<html></html>", "html.parser")) is None
    assert (
        fw._find_probability_table(cme_fedwatch.BeautifulSoup("<table><tr><td>plain</td></tr></table>", "html.parser"))
        is not None
    )
    assert (
        fw._find_probability_table(
            cme_fedwatch.BeautifulSoup(
                "<table><caption>TARGET RATE PROB</caption><tr><td>x</td></tr></table>", "html.parser"
            )
        )
        is not None
    )
    assert (
        fw._find_probability_table(
            cme_fedwatch.BeautifulSoup(
                "<table><tr><td>plain</td></tr></table><table><tr><td>4.25-4.50 (Current)</td></tr></table>",
                "html.parser",
            )
        )
        is not None
    )
    assert (
        fw._find_probability_table(
            cme_fedwatch.BeautifulSoup(
                "<table><tr><td>4.0-4.25</td><td>90%</td></tr><tr><td>4.25-4.50</td><td>10%</td></tr></table>",
                "html.parser",
            )
        )
        is not None
    )
    assert (
        fw._find_probability_table(cme_fedwatch.BeautifulSoup("<table><tr><td>a</td></tr></table>" * 5, "html.parser"))
        is not None
    )

    # _get_fallback_policy_rate: DB InterestRate / SystemConfig / None in thread + run_coroutine_threadsafe + main-thread skip + settings + env + None
    monkeypatch.setenv("DEFAULT_FED_FUNDS_RATE", "invalid-float")
    with monkeypatch.context() as mp:
        mp.setattr("monika.core.config.settings.get_settings", lambda: {"macro": {"fed_funds_rate": None}})
        assert fw._get_fallback_policy_rate() is None

        mp.setattr("monika.core.config.settings.get_settings", lambda: {"macro": {"fed_funds_rate": 4.75}})
        assert fw._get_fallback_policy_rate() == pytest.approx(0.0475)

        mp.setattr("monika.core.config.settings.get_settings", lambda: (_ for _ in ()).throw(RuntimeError("cfg err")))
        assert fw._get_fallback_policy_rate() is None  # main thread skips asyncio loop, invalid env -> None

        mp.setenv("DEFAULT_FED_FUNDS_RATE", "4.50")
        assert fw._get_fallback_policy_rate() == pytest.approx(0.045)

    # Exercise DB paths in worker thread where no running loop exists, plus run_coroutine_threadsafe & empty DB None!
    from sqlalchemy.ext.asyncio import async_sessionmaker, create_async_engine

    db_file = tmp_path / "fw_test.db"
    eng = create_async_engine(f"sqlite+aiosqlite:///{db_file}")
    async with eng.begin() as conn:
        await conn.run_sync(InterestRate.metadata.create_all)
    sm = async_sessionmaker(eng, expire_on_commit=False)

    async with sm() as s_fw:
        s_fw.add(InterestRate(bank="FED", rate_percent=4.65, effective_date=datetime(2026, 11, 1, tzinfo=UTC)))
        s_fw.add(SystemConfig(key="fed_funds_rate", value="4.55"))
        await s_fw.commit()

    def _run_db_fallback_in_thread() -> float | None:
        return fw._get_fallback_policy_rate()

    out_rate: list[float | None] = []
    with monkeypatch.context() as mp:
        mp.setattr("monika.infrastructure.database.db.get_session", lambda: sm())
        th = threading.Thread(target=lambda: out_rate.append(_run_db_fallback_in_thread()))
        th.start()
        th.join(timeout=5.0)
    assert out_rate[0] == pytest.approx(0.0465)

    # Clear InterestRate -> hit SystemConfig fallback
    async with sm() as s_fw2:
        from sqlalchemy import delete as sa_delete

        await s_fw2.execute(sa_delete(InterestRate))
        await s_fw2.commit()
    out_cfg: list[float | None] = []
    with monkeypatch.context() as mp:
        mp.setattr("monika.infrastructure.database.db.get_session", lambda: sm())
        th2 = threading.Thread(target=lambda: out_cfg.append(_run_db_fallback_in_thread()))
        th2.start()
        th2.join(timeout=5.0)
    assert out_cfg[0] == pytest.approx(0.0455)

    # Clear SystemConfig too -> hit DB return None (241) via worker thread & run_coroutine_threadsafe (254-255)
    async with sm() as s_fw3:
        from sqlalchemy import delete as sa_delete2

        await s_fw3.execute(sa_delete2(SystemConfig))
        await s_fw3.commit()
    out_empty: list[float | None] = []
    main_loop = asyncio.get_running_loop()
    with monkeypatch.context() as mp:
        mp.setattr("monika.infrastructure.database.db.get_session", lambda: sm())
        th3 = threading.Thread(target=lambda: out_empty.append(_run_db_fallback_in_thread()))
        th3.start()
        th3.join(timeout=5.0)
        mp.setenv("DEFAULT_FED_FUNDS_RATE", "")
        mp.setattr("monika.core.config.settings.get_settings", lambda: {})
        out_ts: list[float | None] = []
        mp.setattr(asyncio, "get_running_loop", lambda: main_loop)

        def _threadsafe_worker() -> None:
            out_ts.append(fw._get_fallback_policy_rate())

        th4 = threading.Thread(target=_threadsafe_worker)
        th4.start()
        while th4.is_alive():
            await asyncio.sleep(0.005)
        th4.join(timeout=5.0)
    assert out_empty == [None] and out_ts == [None]
    await eng.dispose()

    # fetch_probabilities full scrape + HOLD / CUT / HIKE / UNKNOWN / retries / exceptions
    fw.page = None
    assert fw.fetch_probabilities() == []

    table_html = """
    <table>
      <tr><th>TARGET RATE</th><th>PROBABILITY</th><th>1D</th><th>1W</th><th>1M</th></tr>
      <tr><td>4.25-4.50 (Current)</td><td>70.0%</td><td>65%</td><td>60%</td><td>55%</td></tr>
      <tr><td>4.00-4.25</td><td>20.0%</td><td>bad</td><td>30%</td><td>35%</td></tr>
      <tr><td>4.50-4.75</td><td>10.0%</td><td>5%</td><td>5%</td><td>5%</td></tr>
      <tr><td>3.75-4.00</td><td>0.0%</td><td>0</td><td>0</td><td>0</td></tr>
      <tr><td>bad-dash</td><td>5.0%</td><td>0</td><td>0</td><td>0</td></tr>
      <tr><td>NoDashRange</td><td>5.0%</td><td>0</td><td>0</td><td>0</td></tr>
      <tr><td>4.25-4.50</td><td>badprob</td><td>0</td><td>0</td><td>0</td></tr>
    </table>
    """
    no_curr_html = """
    <table>
      <tr><th>TARGET RATE</th><th>PROBABILITY</th><th>1D</th><th>1W</th><th>1M</th></tr>
      <tr><td>4.25-bad (Current)</td><td>100.0%</td><td>0</td><td>0</td><td>0</td></tr>
      <tr><td>4.25-4.50</td><td>100.0%</td><td>0</td><td>0</td><td>0</td></tr>
      <tr><td>bad-dash</td><td>0.0%</td><td>0</td><td>0</td><td>0</td></tr>
    </table>
    """
    prob_page = _FedPage()
    prob_frame = _FedFrame()
    prob_frame.html = table_html
    tab0_id = "ctl00_MainContent_ucViewControl_IntegratedFedWatchTool_uccv_lvMeetings_ctrl0_lbMeeting"
    tab1_id = "ctl00_MainContent_ucViewControl_IntegratedFedWatchTool_uccv_lvMeetings_ctrl1_lbMeeting"
    tab2_id = "ctl00_MainContent_ucViewControl_IntegratedFedWatchTool_uccv_lvMeetings_ctrl2_lbMeeting"
    prob_frame.ele_map[f'xpath://a[@id="{tab0_id}"]'] = _FedTab("18 Dec 2026")
    prob_frame.ele_seq[tab1_id] = [
        ContextLostError("ctx lost"),
        _FedTab("29 Jan 2027", click_exc=RuntimeError("tab click boom")),
        _FedTab("29 Jan 2027"),
    ]
    prob_frame.ele_map[f'xpath://a[@id="{tab2_id}"]'] = None
    prob_page.frames = [prob_frame, None, RuntimeError("refetch err")]
    # lxml fallback + fallback policy rate None on second meeting + empty final_probs
    monkeypatch.setattr(base_scraper, "ChromiumPage", lambda opts: prob_page)
    fw_full = cme_fedwatch.FedWatchScraper()
    fw_full.max_meetings = 3
    with monkeypatch.context() as mp:
        mp.setattr(
            fw_full,
            "_locate_quikstrike_iframe",
            lambda max_wait_seconds=30: None if getattr(fw_full, "_ret_none_loc", False) else prob_frame,
        )
        orig_bs = cme_fedwatch.BeautifulSoup

        def _fed_bs(markup: str, parser: str = "html.parser", **kw: object) -> object:
            if parser == "lxml":
                prob_frame.html = no_curr_html
                raise RuntimeError("no lxml")
            return orig_bs(markup, parser, **kw)

        mp.setattr(cme_fedwatch, "BeautifulSoup", _fed_bs)
        mp.setenv("DEFAULT_FED_FUNDS_RATE", "")
        mp.setattr("monika.core.config.settings.get_settings", lambda: {})
        meetings = fw_full.fetch_probabilities()
        assert len(meetings) == 2 and meetings[1].current_rate_ref == "UNKNOWN"
        fw_full.close()

    # Tab loop ContextLostError (get_frame raises -> 474-475) & RuntimeError (fresh_iframe=None -> 483->321) + attempt loop break (323) & outer loop break (314)
    fw_err_tab = cme_fedwatch.FedWatchScraper()
    fw_err_tab.max_meetings = 2
    err_page = _FedPage()
    err_frame = _FedFrame()
    err_frame.html = "<table><tr><td>bad</td></tr></table>"
    err_frame.ele_seq[tab0_id] = [
        ContextLostError("ctx2"),
        RuntimeError("gen2"),
        _FedTab("M0"),
    ]
    err_page.frames = [None, None]
    fw_err_tab.page = err_page
    with monkeypatch.context() as mp:

        def _gf_none(sel: str) -> object:
            return None

        setattr(err_page, "get_frame", _gf_none)
        cnt_loc = {"n": 0}

        def _loc_sw(max_wait_seconds=30):
            cnt_loc["n"] += 1
            if cnt_loc["n"] == 1:
                return err_frame
            if cnt_loc["n"] == 2:
                raise RuntimeError("loc boom on ctx")
            return None

        mp.setattr(fw_err_tab, "_locate_quikstrike_iframe", _loc_sw)
        mp.setattr(
            fw_err_tab,
            "_wait_for_quikstrike_settled",
            lambda iframe, timeout=3.0: setattr(fw_err_tab, "is_closed", True),
        )
        fw_err_tab.fetch_probabilities()  # hits 314 on i=1!

        # Also cover ContextLostError with fresh_iframe=None (472->321) + tab_err with _locate raising (485-486)
        # + "(Current)" row without '-' (357->363)
        fw_err_tab.is_closed = False
        err_frame.html = (
            "<table><tr><th>TARGET RATE</th><th>PROBABILITY</th><th>1D</th><th>1W</th><th>1M</th></tr>"
            "<tr><td>4.50 (Current)</td><td>100.0%</td><td>0</td><td>0</td><td>0</td></tr>"
            "<tr><td>4.25-4.50</td><td>100.0%</td><td>0</td><td>0</td><td>0</td></tr></table>"
        )
        cnt_loc["n"] = 0
        err_frame.ele_seq[tab0_id] = [
            ContextLostError("ctx_none"),
            RuntimeError("gen_raise"),
            _FedTab("19 Mar 2027"),
        ]

        def _loc_sw2(max_wait_seconds=30):
            cnt_loc["n"] += 1
            if cnt_loc["n"] == 1:
                return err_frame
            if cnt_loc["n"] == 2:
                return None
            if cnt_loc["n"] == 3:
                raise RuntimeError("loc boom on tab_err")
            return err_frame

        mp.setattr(fw_err_tab, "_locate_quikstrike_iframe", _loc_sw2)
        mp.setattr(fw_err_tab, "_wait_for_quikstrike_settled", lambda iframe, timeout=3.0: None)
        res_nodash = fw_err_tab.fetch_probabilities()
        assert len(res_nodash) == 1 and res_nodash[0].current_rate_ref == "UNKNOWN"

        fw_err_tab.is_closed = False
        cnt_loc["n"] = 0
        err_frame.ele_seq[tab0_id] = [
            _FedTab("M0", click_exc=RuntimeError("attempt0 fail")),
        ]
        mp.setattr(fw_err_tab, "_locate_quikstrike_iframe", lambda max_wait_seconds=30: err_frame)
        mp.setattr(
            err_frame,
            "run_js",
            lambda *a: False,
        )
        orig_tab_ele = _FedFrame.ele

        def _close_after_tab0(sel: str, timeout: float = 1.5) -> object:
            res = orig_tab_ele(err_frame, sel, timeout=timeout)
            if tab0_id in sel:
                fw_err_tab.is_closed = True
            return res

        setattr(err_frame, "ele", _close_after_tab0)
        fw_err_tab.fetch_probabilities()  # hits 323 on attempt=1!
        fw_err_tab.is_closed = False
    fw_err_tab.close()

    # Outer get exception (493-494) & missing table retries (459-462)
    miss_tbl_frame = _FedFrame()
    miss_tbl_frame.html = "<html></html>"
    miss_tbl_frame.ele_map[f'xpath://a[@id="{tab0_id}"]'] = _FedTab("18 Dec 2026")
    fw_miss = cme_fedwatch.FedWatchScraper()
    fw_miss.max_meetings = 1
    prob_page.frames = [miss_tbl_frame]
    fw_miss.page = prob_page
    with monkeypatch.context() as mp:
        mp.setattr(fw_miss, "_locate_quikstrike_iframe", lambda max_wait_seconds=30: miss_tbl_frame)
        assert fw_miss.fetch_probabilities() == []

    prob_page.get_raises = True
    assert fw_miss.fetch_probabilities() == []
    fw_miss.close()
    fw.close()
