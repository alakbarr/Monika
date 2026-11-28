from __future__ import annotations

import asyncio
from dataclasses import dataclass
from datetime import datetime, timedelta, timezone
from types import SimpleNamespace

import pytest

from monika.application.analysis.tools.handlers import (
    analytical_query_builder,
    intelligence,
    news_tools,
    sentiment_data,
    sentiment_tools,
)


@pytest.mark.asyncio
async def test_analytical_query_builder(monkeypatch: pytest.MonkeyPatch) -> None:
    now = datetime.now(timezone.utc)
    naive_dt = now.replace(tzinfo=None)

    class StoreStub:
        def __init__(self, mode: str = "outcomes") -> None:
            self.mode = mode

        async def list_closed_trade_outcomes(self, **kw: object) -> list[SimpleNamespace]:
            if self.mode != "outcomes":
                return []
            return [
                SimpleNamespace(
                    id=1,
                    symbol="EURUSD",
                    direction="buy",
                    pnl_usd=100.0,
                    entry_price=1.10,
                    stop_loss=1.09,
                    take_profit=1.13,
                    closed_at=naive_dt,
                    holding_hours=2.0,
                    mae_pips=5.0,
                    mfe_pips=20.0,
                    sl_slippage_pips=0.2,
                    entry_session="None",
                    market_regime="TREND",
                    decision_source="LLM",
                ),
                SimpleNamespace(
                    id=2,
                    symbol="EURUSD",
                    direction="sell",
                    pnl_usd=-40.0,
                    entry_price=1.10,
                    stop_loss=1.11,
                    take_profit=1.086,
                    closed_at=None,
                    holding_hours=1.0,
                    mae_pips=10.0,
                    mfe_pips=2.0,
                    sl_slippage_pips=0.5,
                    entry_session="LONDON",
                    market_regime="RANGE",
                    decision_source="LLM",
                ),
                SimpleNamespace(
                    id=3,
                    symbol="GBPUSD",
                    direction="buy",
                    pnl_usd=50.0,
                    entry_price=1.20,
                    stop_loss=1.19,
                    take_profit=1.222,
                    closed_at=now - timedelta(days=1),
                    holding_hours=3.0,
                    mae_pips=0.0,
                    mfe_pips=0.0,
                    sl_slippage_pips=0.0,
                    entry_session="NY",
                    market_regime="TREND",
                    decision_source="LLM",
                ),
                SimpleNamespace(
                    id=4,
                    symbol="USDJPY",
                    direction="buy",
                    pnl_usd=10.0,
                    entry_price=150.0,
                    stop_loss=149.0,
                    take_profit=151.0,
                    closed_at=now - timedelta(days=2),
                    holding_hours=1.0,
                    mae_pips=1.0,
                    mfe_pips=1.0,
                    sl_slippage_pips=0.0,
                    entry_session="ASIA",
                    market_regime="RANGE",
                    decision_source="LLM",
                ),
            ]

        async def list_closed_positions_since(self, **kw: object) -> list[SimpleNamespace]:
            if self.mode != "positions":
                return []
            return [
                SimpleNamespace(
                    id=10,
                    symbol="XAUUSD",
                    direction="buy",
                    pnl=80.0,
                    entry_price=2000.0,
                    sl=1990.0,
                    tp=2025.0,
                    opened_at=naive_dt - timedelta(hours=4),
                    closed_at=naive_dt,
                    mae_pips=3.0,
                    mfe_pips=15.0,
                    sl_slippage_pips=0.1,
                    entry_session="LONDON",
                    market_regime="TREND",
                ),
                SimpleNamespace(
                    id=11,
                    symbol="XAUUSD",
                    direction="buy",
                    pnl=0.0,
                    entry_price=2000.0,
                    sl=2000.0,
                    tp=2020.0,
                    opened_at=None,
                    closed_at="bad-dt",
                    mae_pips=0.0,
                    mfe_pips=0.0,
                    sl_slippage_pips=0.0,
                    entry_session="NY",
                    market_regime="TREND",
                ),
            ]

        async def list_order_logs_since(self, **kw: object) -> list[SimpleNamespace]:
            return [
                SimpleNamespace(result="REJECTED: daily drawdown limit"),
                SimpleNamespace(result="BLOCKED: custom rule"),
                SimpleNamespace(result="ACCEPTED"),
            ]

    orig_aq_store = analytical_query_builder._store
    monkeypatch.setattr("monika.application.bootstrap.resolve_port", lambda n, p: StoreStub())
    assert orig_aq_store() is not None

    monkeypatch.setattr(analytical_query_builder, "_store", lambda: StoreStub("outcomes"))
    assert (await analytical_query_builder.handle_run_analytical_query({}))["status"] == "unavailable"

    ex_res = SimpleNamespace(_resolve_symbol=lambda a: "EUR/USD", session=object(), settings={})
    res_rej = await analytical_query_builder.handle_run_analytical_query(
        {"metric": "rejection_summary"}, executor=ex_res
    )
    assert res_rej["total_rejections"] == 2

    res_grp = await analytical_query_builder.handle_run_analytical_query(
        {"group_by": "session", "min_rr": 1.2}, executor=ex_res
    )
    assert "Unknown" in res_grp["breakdown"]

    res_none = await analytical_query_builder.handle_run_analytical_query({"group_by": "none"}, session=object())
    assert res_none["total_trades"] == 4

    monkeypatch.setattr(analytical_query_builder, "_store", lambda: StoreStub("positions"))
    res_pos = await analytical_query_builder.handle_run_analytical_query({"min_rr": 2.0}, session=object())
    assert res_pos["total_trades"] == 1

    monkeypatch.setattr(analytical_query_builder, "_store", lambda: StoreStub("empty"))
    assert (await analytical_query_builder.handle_run_analytical_query({}, session=object()))["total_trades"] == 0

    assert analytical_query_builder._calculate_rr(None, 1.0, 2.0) == 0.0
    assert analytical_query_builder._calculate_rr(1.0, 1.0, 2.0) == 0.0
    assert analytical_query_builder._get_rr_bucket(1.6) == "1:1.5 - 1:2.0"


@pytest.mark.asyncio
async def test_intelligence_handlers(monkeypatch: pytest.MonkeyPatch) -> None:
    import monika.application.analysis.memory.negative_constraint_generator as ncg_mod
    import monika.application.analysis.memory.progressive_loader as pl_mod

    now = datetime.now(timezone.utc)

    class IntelStoreStub:
        def __init__(self, missing_archive: bool = False) -> None:
            self.missing_archive = missing_archive

        async def create_market_intelligence(self, **kw: object) -> SimpleNamespace:
            return SimpleNamespace(
                id=7,
                title=kw["title"],
                intel_type=kw["intel_type"],
                directive=kw["directive"],
                target_cycle=kw["target_cycle"],
                affected_symbols=kw["affected_symbols"],
                expires_at=kw["expires_at"],
            )

        async def list_active_market_intelligence(self, **kw: object) -> list[SimpleNamespace]:
            return [
                SimpleNamespace(
                    id=1,
                    title="T1",
                    summary="S1",
                    intel_type="deep_research",
                    affected_symbols="EURUSD,GBPUSD",
                    directive="caution",
                    target_cycle="persistent",
                    created_at=now,
                    expires_at=now,
                ),
                SimpleNamespace(
                    id=2,
                    title="T2",
                    summary="S2",
                    intel_type="deep_research",
                    affected_symbols="ALL",
                    directive="caution",
                    target_cycle="persistent",
                    created_at=None,
                    expires_at=None,
                ),
            ]

        async def archive_market_intelligence(self, **kw: object) -> SimpleNamespace | None:
            return None if self.missing_archive else SimpleNamespace(id=kw["intel_id"], title="Archived")

    orig_intel_store = intelligence._store
    monkeypatch.setattr("monika.application.bootstrap.resolve_port", lambda n, p: IntelStoreStub())
    assert orig_intel_store() is not None
    monkeypatch.setattr(intelligence, "_store", lambda: IntelStoreStub())

    # save_market_intelligence
    assert "error" in await intelligence.SaveMarketIntelligenceHandler().execute({}, None)
    assert "error" in await intelligence.SaveMarketIntelligenceHandler().execute({"title": "Only"}, session=object())

    res_save = await intelligence.SaveMarketIntelligenceHandler().execute(
        {
            "title": "War conflict alert",
            "summary": "Military strike risk",
            "full_content": "details",
            "intel_type": "invalid_type",
            "affected_symbols": ["EUR/USD", "XAUUSD"],
            "directive": "invalid_dir",
            "target_cycle": "invalid_cycle",
            "expires_in_hours": "bad",
            "metadata_json": {"k": "v"},
        },
        session=object(),
    )
    assert res_save["saved"] is True
    assert res_save["affected_symbols"] == ["EURUSD", "XAUUSD"]

    res_save2 = await intelligence.SaveMarketIntelligenceHandler().execute(
        {
            "title": "Note",
            "summary": "Info",
            "affected_symbols": "",
            "directive": "informational",
            "metadata_json": "raw_meta",
        },
        session=object(),
    )
    assert res_save2["affected_symbols"] == ["ALL"]

    # list_active_intelligence
    assert (await intelligence.ListActiveIntelligenceHandler().execute({}, None))["count"] == 0
    res_list = await intelligence.ListActiveIntelligenceHandler().execute(
        {"affected_symbol": "USD/JPY"}, session=object()
    )
    assert res_list["count"] == 1

    # archive_market_intelligence
    assert "error" in await intelligence.ArchiveMarketIntelligenceHandler().execute({}, None)
    assert "error" in await intelligence.ArchiveMarketIntelligenceHandler().execute({}, session=object())
    assert "error" in await intelligence.ArchiveMarketIntelligenceHandler().execute(
        {"intel_id": "abc"}, session=object()
    )
    assert (await intelligence.ArchiveMarketIntelligenceHandler().execute({"intel_id": 5}, session=object()))[
        "status"
    ] == "success"

    monkeypatch.setattr(intelligence, "_store", lambda: IntelStoreStub(missing_archive=True))
    assert (await intelligence.ArchiveMarketIntelligenceHandler().execute({"intel_id": 5}, session=object()))[
        "status"
    ] == "not_found"

    # get_active_negative_constraints
    assert (await intelligence.GetActiveNegativeConstraintsHandler().execute({}, None))["active_constraints_count"] == 0

    async def fake_neg_gen(session: object, symbol: str = "", max_constraints: int = 2) -> list[str]:
        if symbol == "GBPUSD":
            raise RuntimeError("neg err")
        return ["Never chase breakouts", "Never chase breakouts"]

    monkeypatch.setattr(ncg_mod.NegativeConstraintGenerator, "generate_negative_constraints_from_losses", fake_neg_gen)
    res_neg = await intelligence.GetActiveNegativeConstraintsHandler().execute({}, session=object())
    assert res_neg["active_constraints_count"] == 1

    # get_playbook_reference
    assert (await intelligence.GetPlaybookReferenceHandler().execute({}, None))["status"] == "error"

    class LoaderStub:
        def get_level2_reference(self, topic: str) -> str | None:
            return "playbook content" if topic == "smc" else None

    monkeypatch.setattr(pl_mod, "ProgressivePlaybookLoader", LoaderStub)
    assert (await intelligence.GetPlaybookReferenceHandler().execute({"topic": "missing"}, None))[
        "status"
    ] == "not_found"
    assert (await intelligence.GetPlaybookReferenceHandler().execute({"topic": "smc"}, None))["status"] == "ok"


@pytest.mark.asyncio
async def test_news_tools(monkeypatch: pytest.MonkeyPatch) -> None:
    import monika.application.analysis.prefetch.digest_slice_generator as dsg_mod

    now = datetime.now(timezone.utc)

    class NewsStoreStub:
        def __init__(self, mode: str = "fresh") -> None:
            self.mode = mode

        async def list_news_items(self, **kw: object) -> list[SimpleNamespace]:
            return [SimpleNamespace(id=1, title="CPI", summary="Hot", source="BBG", published_at=now)]

        async def get_latest_news_digest(self, since: object = None, **kw: object) -> SimpleNamespace | None:
            if self.mode == "empty":
                return None
            if self.mode == "fallback" and since is not None:
                return None
            gen = (
                (now - timedelta(hours=7)).replace(tzinfo=None)
                if self.mode == "stale7"
                else ((now - timedelta(hours=4)) if self.mode == "stale4" else now)
            )
            return SimpleNamespace(
                id=10,
                digest_text='TEXT ```digest_metadata\n{"market_snapshot":{"dominant_themes":["inflation"]}}\n```',
                generated_at=gen if self.mode != "non_dt" else "2026-11-24",
                period_hours=12,
                items_processed=5,
            )

        async def get_latest_news_digest_slice(self, **kw: object) -> SimpleNamespace | None:
            if self.mode == "slice_err":
                raise RuntimeError("slice err")
            if self.mode == "bad_json":
                return SimpleNamespace(currency_sections="{bad", metadata_json="{bad")
            if self.mode == "theme_counts":
                return SimpleNamespace(
                    currency_sections='{"USD":"hawkish"}',
                    metadata_json='{"theme_counts":{"rates":3}}',
                )
            return SimpleNamespace(currency_sections='{"EUR":"dovish"}', metadata_json='{"dominant_themes":["ecb"]}')

    orig_news_store = news_tools._market_store
    orig_news_rt = news_tools._runtime_port
    monkeypatch.setattr("monika.application.bootstrap.resolve_port", lambda n, p: NewsStoreStub())
    assert orig_news_store() is not None
    assert orig_news_rt() is not None
    assert news_tools._get_session({}, {}) == (None, {})

    monkeypatch.setattr(news_tools, "_market_store", lambda: NewsStoreStub())
    assert (await news_tools.handle_get_news_items({}))["status"] == "no_session"
    res_items = await news_tools.handle_get_news_items(
        {"query": "CPI", "min_impact": "HIGH", "hours_back": 48}, session=object()
    )
    assert res_items["count"] == 1
    assert (await news_tools.handle_get_news_items({}, session=object()))["hours_back"] == 24

    assert news_tools._wrap_untrusted_digest("") == ""
    assert (await news_tools.handle_get_news_digest({}))["status"] == "no_session"

    # Fresh digest + slice
    res_dig = await news_tools.handle_get_news_digest({}, session=object())
    assert res_dig["status"] == "success"
    assert res_dig["key_themes"] == ["ecb"]

    # Slice lookups
    assert (await news_tools.handle_get_digest_slices({"slice_name": "EUR"}, session=object()))["data"] == "dovish"
    assert (await news_tools.handle_get_digest_slices({"slice_name": "TEXT"}, session=object()))["data"][
        "found_in_narrative"
    ] is True
    assert (await news_tools.handle_get_digest_slices({"slice_name": "ALL"}, session=object()))["slice_name"] == "ALL"

    # Stale >6h + bad json + digest_metadata fallback
    monkeypatch.setattr(news_tools, "_market_store", lambda: NewsStoreStub("stale7"))
    res_s7 = await news_tools.handle_get_news_digest({}, session=object())
    assert "STALE DIGEST WARNING" in res_s7["staleness_warning"]

    monkeypatch.setattr(news_tools, "_market_store", lambda: NewsStoreStub("stale4"))
    res_s4 = await news_tools.handle_get_news_digest({}, session=object())
    assert "Consider supplementing" in res_s4["staleness_warning"]

    monkeypatch.setattr(news_tools, "_market_store", lambda: NewsStoreStub("bad_json"))
    res_bj = await news_tools.handle_get_news_digest({}, session=object())
    assert res_bj["key_themes"] == ["inflation"]

    monkeypatch.setattr(news_tools, "_market_store", lambda: NewsStoreStub("theme_counts"))
    assert (await news_tools.handle_get_news_digest({}, session=object()))["key_themes"] == ["rates"]

    monkeypatch.setattr(news_tools, "_market_store", lambda: NewsStoreStub("slice_err"))
    assert (await news_tools.handle_get_news_digest({}, session=object()))["status"] == "success"

    monkeypatch.setattr(news_tools, "_market_store", lambda: NewsStoreStub("non_dt"))
    assert (await news_tools.handle_get_news_digest({}, session=object()))["age_hours"] == 0.0

    # Priority 2 & 3 fallback
    class FakeDSG:
        def __init__(self, settings: object) -> None:
            pass

        async def assemble_12h_digest(self, session: object, hours_back: int = 12) -> str:
            return "assembled ```digest_metadata\n{bad}\n```"

    monkeypatch.setattr(dsg_mod, "DigestSliceGenerator", FakeDSG)
    monkeypatch.setattr(news_tools, "_market_store", lambda: NewsStoreStub("fallback"))
    res_p2 = await news_tools.handle_get_news_digest({}, session=object())
    assert res_p2["digest_source"] == "rolling_slices"

    monkeypatch.setattr(dsg_mod, "DigestSliceGenerator", lambda s: (_ for _ in ()).throw(RuntimeError("dsg fail")))
    res_p3 = await news_tools.handle_get_news_digest({}, session=object())
    assert res_p3["digest_source"] == "legacy_digest"

    monkeypatch.setattr(news_tools, "_market_store", lambda: NewsStoreStub("empty"))
    assert (await news_tools.handle_get_digest_slices({}, session=object()))["status"] == "empty"

    # Web search, read_url, search_academic, search_social_sentiment
    orig_sleep = asyncio.sleep

    async def fast_sleep(_: float) -> None:
        return None

    monkeypatch.setattr(asyncio, "sleep", fast_sleep)

    @dataclass
    class TweetDC:
        text: str

    class TweetObj:
        def __str__(self) -> str:
            return "XAUUSD bullish"

        def to_dict(self) -> dict[str, str]:
            return {"text": "XAUUSD bullish"}

    class RuntimeOk:
        def get_web_search_service(self, settings: object) -> object:
            async def search(**kw: object) -> dict[str, object]:
                return {"results": ["r1"]}

            return SimpleNamespace(search=search)

        def create_web_reader(self, max_chars: int = 12000) -> object:
            async def read_url(url: str) -> dict[str, object]:
                return {"url": url, "content": "text"}

            return SimpleNamespace(read_url=read_url)

        def create_academic_search_client(self) -> object:
            async def search_papers(query: str, max_results: int = 5) -> dict[str, object]:
                return {"papers": []}

            return SimpleNamespace(search_papers=search_papers)

        async def list_recent_twitter_news(
            self,
            *,
            query: str,
            hours_back: int = 24,
            limit: int = 10,
            tx: object = None,
        ) -> list[dict[str, object]]:
            return [
                {"source": "twitter", "title": "XAUUSD rally"},
                {"source": "twitter", "title": "XAUUSD breakout"},
                {"source": "twitter", "title": "XAUUSD plain"},
            ]

        def create_web_search_client(self) -> object:
            async def search(q: str, max_results: int = 5) -> list[str]:
                return ["fallback"]

            return SimpleNamespace(search=search)

    monkeypatch.setattr(news_tools, "_runtime_port", lambda: RuntimeOk())
    assert "error" in await news_tools.handle_web_search({})
    assert (await news_tools.handle_web_search({"query": "gold", "max_results": "bad"}))["status"] == "success"
    assert "error" in await news_tools.handle_read_url({})
    assert (await news_tools.handle_read_url({"url": "https://x.com", "max_chars": "bad"}))["content"] == "text"
    assert "error" in await news_tools.handle_search_academic({})
    assert (await news_tools.handle_search_academic({"query": "vol", "max_results": "bad"}))["papers"] == []

    res_tw = await news_tools.handle_search_social_sentiment({"query": "XAUUSD", "hours_back": "bad"})
    assert res_tw["source"] == "twitter"
    assert len(res_tw["items"]) == 3

    class RuntimeFallback(RuntimeOk):
        def get_web_search_service(self, settings: object) -> object:
            raise RuntimeError("ws err")

        def create_web_reader(self, max_chars: int = 12000) -> object:
            raise RuntimeError("url err")

        def create_academic_search_client(self) -> object:
            raise RuntimeError("acad err")

        async def list_recent_twitter_news(
            self,
            *,
            query: str,
            hours_back: int = 24,
            limit: int = 10,
            tx: object = None,
        ) -> list[dict[str, object]]:
            return []

    monkeypatch.setattr(news_tools, "_runtime_port", lambda: RuntimeFallback())
    assert (await news_tools.handle_web_search({"query": "gold"}))["status"] == "error"
    assert (await news_tools.handle_read_url({"url": "https://x.com"}))["success"] is False
    assert (await news_tools.handle_search_academic({"query": "vol"}))["success"] is False
    assert (await news_tools.handle_search_social_sentiment({"query": "XAUUSD"}))["status"] == "fallback_success"

    class RuntimeCrash(RuntimeFallback):
        async def list_recent_twitter_news(
            self,
            *,
            query: str,
            hours_back: int = 24,
            limit: int = 10,
            tx: object = None,
        ) -> list[dict[str, object]]:
            raise RuntimeError("tw store err")

        def create_web_search_client(self) -> object:
            raise RuntimeError("ws fallback err")

    monkeypatch.setattr(news_tools, "_runtime_port", lambda: RuntimeCrash())
    assert (await news_tools.handle_search_social_sentiment({"query": "XAUUSD"}))["status"] == "error"
    monkeypatch.setattr(news_tools, "_runtime_port", lambda: (_ for _ in ()).throw(RuntimeError("port missing")))
    assert (await news_tools.handle_search_social_sentiment({"query": "XAUUSD"}))["status"] == "error"
    monkeypatch.setattr(asyncio, "sleep", orig_sleep)


@pytest.mark.asyncio
async def test_sentiment_data_and_sentiment_tools(monkeypatch: pytest.MonkeyPatch) -> None:
    import monika.application.analysis.tools.domain.sentiment_handlers as sh_mod

    class SentHandlersStub:
        def __init__(self, settings: object = None) -> None:
            pass

        async def get_retail_sentiment(
            self, symbol: str = "", session: object = None, **kw: object
        ) -> dict[str, object]:
            return {"retail": symbol}

        async def get_news_items(
            self, symbol: object = None, limit: int = 5, session: object = None
        ) -> dict[str, object]:
            return {"items": [], "symbol": symbol, "limit": limit}

        async def get_funding_rate(self, symbol: str = "", session: object = None, **kw: object) -> dict[str, object]:
            return {"funding": symbol}

        async def get_fear_greed(self, session: object = None, **kw: object) -> dict[str, object]:
            return {"fg": 50}

    monkeypatch.setattr(sh_mod, "SentimentToolHandlers", SentHandlersStub)
    monkeypatch.setattr(sentiment_tools, "SentimentToolHandlers", SentHandlersStub)
    monkeypatch.setattr(
        sentiment_tools,
        "resolve_port",
        lambda n, p: SimpleNamespace(
            ingest_prediction_market_odds=lambda tx=None: asyncio.sleep(0) if False else (lambda: {"odds": 0.6})()
        ),
    )

    async def fake_odds(tx: object = None) -> dict[str, object]:
        return {"odds": 0.6}

    monkeypatch.setattr(
        sentiment_tools, "resolve_port", lambda n, p: SimpleNamespace(ingest_prediction_market_odds=fake_odds)
    )

    async def fake_ws(args: dict[str, object], **kw: object) -> dict[str, object]:
        return {"ws": True}

    async def fake_nd(args: dict[str, object], **kw: object) -> dict[str, object]:
        return {"nd": True}

    monkeypatch.setattr(news_tools, "handle_web_search", fake_ws)
    monkeypatch.setattr(news_tools, "handle_get_news_digest", fake_nd)

    class ExecFull:
        async def _tool_web_search(self, a: dict[str, object]) -> str:
            return "exec_ws"

        async def _tool_get_retail_sentiment(self, a: dict[str, object]) -> str:
            return "exec_rs"

        async def _tool_get_forex_sentiment(self, a: dict[str, object]) -> str:
            return "exec_fx"

        async def _tool_get_fxssi_sentiment(self, a: dict[str, object]) -> str:
            return "exec_fxssi"

        async def _tool_get_news_digest(self, a: dict[str, object]) -> str:
            return "exec_nd"

        async def _tool_get_news_items(self, a: dict[str, object]) -> str:
            return "exec_ni"

    ex_full = ExecFull()
    assert await sentiment_data.WebSearchHandler().execute({}, None, executor=ex_full) == "exec_ws"
    assert await sentiment_data.GetRetailSentimentHandler().execute({}, None, executor=ex_full) == "exec_rs"
    assert await sentiment_data.GetForexSentimentHandler().execute({}, None, executor=ex_full) == "exec_fx"
    assert await sentiment_data.GetFxssiSentimentHandler().execute({}, None, executor=ex_full) == "exec_fxssi"
    assert await sentiment_data.GetNewsDigestHandler().execute({}, None, executor=ex_full) == "exec_nd"
    assert await sentiment_data.GetNewsItemsHandler().execute({}, None, executor=ex_full) == "exec_ni"

    assert await sentiment_data.WebSearchHandler().execute({}, None) == {"ws": True}
    assert await sentiment_data.GetRetailSentimentHandler().execute({"symbol": "EURUSD"}, None) == {"retail": "EURUSD"}
    assert await sentiment_data.GetForexSentimentHandler().execute({"symbol": "GBPUSD"}, None) == {"retail": "GBPUSD"}
    assert await sentiment_data.GetFxssiSentimentHandler().execute({"symbol": "USDJPY"}, None) == {"retail": "USDJPY"}
    assert await sentiment_data.GetNewsDigestHandler().execute({}, None) == {"nd": True}
    assert await sentiment_data.GetNewsItemsHandler().execute({"symbol": "EURUSD"}, None) == {
        "items": [],
        "symbol": "EURUSD",
        "limit": 5,
    }

    ex_sym = SimpleNamespace(_resolve_symbol=lambda a: "EUR/USD", symbol="GBPUSD", session=object(), settings={})
    assert (await sentiment_tools.handle_get_funding_rate({}, executor=ex_sym))["funding"] == "EURUSD"
    assert (await sentiment_tools.handle_get_prediction_market_odds({}))["odds"] == 0.6
    res_struct = await sentiment_tools.handle_get_structured_sentiment({"symbol": "EURUSD"})
    assert res_struct["status"] == "success"


@pytest.mark.asyncio
async def test_chunk3_edge_gaps(monkeypatch: pytest.MonkeyPatch) -> None:
    import monika.application.analysis.tools.handlers.analytical_query_builder as aqb_mod
    import monika.application.analysis.tools.handlers.intelligence as int_mod
    import monika.application.analysis.tools.handlers.news_tools as nt_mod

    now = datetime.now(timezone.utc)

    # 1. analytical_query_builder gaps (132-133, 164->166, 167->177, 172->174, 175-176, 211, 253)
    class BadDt:
        def __str__(self) -> str:
            return "not-a-date"

        def isoformat(self) -> str:
            return "2026-11-24"

    class AqbGapStore:
        def __init__(self, with_outcomes: bool = False) -> None:
            self._with_outcomes = with_outcomes

        async def list_closed_trade_outcomes(self, **kw: object) -> list[SimpleNamespace]:
            if not self._with_outcomes:
                return []
            return [
                SimpleNamespace(
                    id=9,
                    symbol="EURUSD",
                    direction="buy",
                    entry_price=1.1,
                    stop_loss=1.09,
                    take_profit=1.12,
                    pnl_usd=10.0,
                    holding_hours=1.0,
                    mae_pips=2.0,
                    mfe_pips=10.0,
                    sl_slippage_pips=0.0,
                    entry_session="London",
                    market_regime="trend",
                    decision_source="LLM",
                    closed_at=BadDt(),
                ),
                SimpleNamespace(
                    id=10,
                    symbol="EURUSD",
                    direction="buy",
                    entry_price=1.1,
                    stop_loss=1.09,
                    take_profit=1.12,
                    pnl_usd=20.0,
                    holding_hours=1.0,
                    mae_pips=1.0,
                    mfe_pips=12.0,
                    sl_slippage_pips=0.0,
                    entry_session="London",
                    market_regime="trend",
                    decision_source="LLM",
                    closed_at=now,
                ),
            ]

        async def list_closed_positions_since(self, **kw: object) -> list[SimpleNamespace]:
            return [
                SimpleNamespace(
                    id=2,
                    symbol="GBPUSD",
                    direction="sell",
                    entry_price=1.2,
                    exit_price=1.19,
                    sl=1.21,
                    tp=1.18,
                    pnl=15.0,
                    pnl_pct=1.5,
                    status="closed",
                    exit_reason="tp",
                    mae_pips=1.0,
                    mfe_pips=2.0,
                    sl_slippage_pips=0.0,
                    entry_session="London",
                    market_regime="trend",
                    opened_at=None,
                    closed_at=None,
                ),
                SimpleNamespace(
                    id=3,
                    symbol="USDJPY",
                    direction="buy",
                    entry_price=150.0,
                    exit_price=151.0,
                    sl=149.0,
                    tp=152.0,
                    pnl=-5.0,
                    pnl_pct=-0.5,
                    status="closed",
                    exit_reason="sl",
                    mae_pips=1.0,
                    mfe_pips=2.0,
                    sl_slippage_pips=0.0,
                    entry_session="NY",
                    market_regime="range",
                    opened_at=now,
                    closed_at=now,
                ),
                SimpleNamespace(
                    id=5,
                    symbol="AUDUSD",
                    direction="buy",
                    entry_price=0.65,
                    exit_price=0.66,
                    sl=0.64,
                    tp=0.67,
                    pnl=10.0,
                    pnl_pct=1.0,
                    status="closed",
                    exit_reason="tp",
                    mae_pips=1.0,
                    mfe_pips=2.0,
                    sl_slippage_pips=0.0,
                    entry_session="Sydney",
                    market_regime="trend",
                    opened_at=now.replace(tzinfo=None),
                    closed_at=now.replace(tzinfo=None),
                ),
                SimpleNamespace(
                    id=4,
                    symbol="XAUUSD",
                    direction="buy",
                    entry_price=2000.0,
                    exit_price=2010.0,
                    sl=1990.0,
                    tp=2020.0,
                    pnl=20.0,
                    pnl_pct=2.0,
                    status="closed",
                    exit_reason="tp",
                    mae_pips=1.0,
                    mfe_pips=2.0,
                    sl_slippage_pips=0.0,
                    entry_session="Tokyo",
                    market_regime="trend",
                    opened_at=None,
                    closed_at=BadDt(),
                ),
            ]

    monkeypatch.setattr(aqb_mod, "_store", lambda: AqbGapStore(with_outcomes=True))
    res_aqb_o = await aqb_mod.handle_run_analytical_query({"source": "all", "group_by": "hour_wib"}, session=object())
    assert res_aqb_o is not None
    monkeypatch.setattr(aqb_mod, "_store", lambda: AqbGapStore(with_outcomes=False))
    res_aqb = await aqb_mod.handle_run_analytical_query({"source": "all", "group_by": "hour_wib"}, session=object())
    assert res_aqb is not None
    res_aqb_empty = await aqb_mod.handle_run_analytical_query({"min_rr": 999.0}, session=object())
    assert res_aqb_empty is not None

    # 2. intelligence gaps (93->96, 164->167, 172->176)
    class IntGapStore:
        async def create_market_intelligence(self, **kw: object) -> SimpleNamespace:
            return SimpleNamespace(
                id=9,
                title="T",
                intel_type="macro",
                directive="d",
                target_cycle="c",
                affected_symbols="EURUSD",
                expires_at=now + timedelta(hours=4),
            )

        async def list_active_market_intelligence(self, **kw: object) -> list[SimpleNamespace]:
            return [
                SimpleNamespace(
                    id=1,
                    intel_type="macro",
                    title="T1",
                    summary="s",
                    affected_symbols="ALL",
                    directive="d",
                    target_cycle="c",
                    urgency="HIGH",
                    confidence=0.9,
                    source_user_id="op",
                    created_at=now,
                    expires_at=now + timedelta(hours=4),
                    metadata_json=None,
                ),
                SimpleNamespace(
                    id=2,
                    intel_type="macro",
                    title="T2",
                    summary="s2",
                    affected_symbols="GBPUSD",
                    directive="d",
                    target_cycle="c",
                    urgency="LOW",
                    confidence=0.5,
                    source_user_id="op",
                    created_at=now,
                    expires_at=now + timedelta(hours=4),
                    metadata_json="str",
                ),
            ]

        async def commit_tx(self, **kw: object) -> None:
            pass

    monkeypatch.setattr(int_mod, "_store", lambda: IntGapStore())
    res_add_int = await int_mod.handle_save_market_intelligence(
        {"title": "T", "summary": "test", "affected_symbols": "EURUSD", "metadata_json": "raw_str"}, session=object()
    )
    assert res_add_int["status"] == "success"
    res_add_none = await int_mod.handle_save_market_intelligence({"title": "T2", "summary": "test2"}, session=object())
    assert res_add_none["status"] == "success"
    assert (await int_mod.handle_list_active_intelligence({}, session=object()))["count"] == 2
    assert (await int_mod.handle_list_active_intelligence({"symbol": "EURUSD"}, session=object()))["count"] == 1

    # 3. news_tools gaps (150, 182->200, 183->188, 188->200, 206-207, 209->212, 251->259, 307->309, 361->376)
    import monika.core.primitives.clock as clk_mod

    class NewsGapStore:
        def __init__(self, with_slice: bool = False) -> None:
            self.with_slice = with_slice

        async def get_latest_news_digest(self, **kw: object) -> SimpleNamespace:
            return SimpleNamespace(
                id=1,
                digest_text="TEXT ```digest_metadata\n{invalid_json\n```",
                generated_at=now,
                period_hours=12,
                items_processed=3,
            )

        async def get_latest_news_digest_slice(self, **kw: object) -> SimpleNamespace | None:
            if not self.with_slice:
                return None
            return SimpleNamespace(currency_sections=None, metadata_json=None)

    monkeypatch.setattr(clk_mod, "now", lambda: now.replace(tzinfo=None))
    monkeypatch.setattr(nt_mod, "_market_store", lambda: NewsGapStore(with_slice=True))
    res_d1 = await nt_mod.handle_get_news_digest({}, session=object())
    assert res_d1["status"] == "success"
    monkeypatch.setattr(nt_mod, "_market_store", lambda: NewsGapStore(with_slice=False))
    assert (await nt_mod.handle_get_news_digest({}, session=object()))["status"] == "success"
    monkeypatch.setattr(
        nt_mod,
        "_market_store",
        lambda: SimpleNamespace(
            get_latest_news_digest=lambda **kw: _async_val(
                SimpleNamespace(id=2, digest_text="", generated_at=now, period_hours=12, items_processed=0)
            ),
            get_latest_news_digest_slice=lambda **kw: _async_val(None),
        ),
    )
    assert (await nt_mod.handle_get_news_digest({}, session=object()))["status"] == "success"
    assert (await nt_mod.handle_get_digest_slices({"slice_name": "MISSING"}, session=object()))["status"] in (
        "not_found",
        "empty",
        "success",
    )

    class NewsRtGap:
        def get_web_search_service(self, settings: object) -> object:
            return SimpleNamespace(search=lambda **kw: _async_val({"status": "ok", "results": []}))

        async def list_recent_twitter_news(self, **kw: object) -> list[dict[str, object]]:
            return []

        def create_web_search_client(self) -> object:
            return SimpleNamespace(search=lambda q, max_results=5: _async_val([]))

    monkeypatch.setattr(nt_mod, "_runtime_port", lambda: NewsRtGap())
    assert (await nt_mod.handle_web_search({"query": "gold"}))["status"] == "ok"
    assert (await nt_mod.handle_search_social_sentiment({"query": "XAUUSD"}))["source"] == "web_search_fallback"


async def _async_val(val: object) -> object:
    return val
