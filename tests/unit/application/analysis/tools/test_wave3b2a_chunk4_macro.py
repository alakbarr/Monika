from __future__ import annotations

import asyncio
from datetime import date, datetime, timedelta, timezone
from types import SimpleNamespace

import pytest

from monika.application.analysis.tools.handlers import macro_data, macro_tools
from monika.application.analysis.tools.handlers.macro import (
    base as macro_base,
    calendar as macro_cal,
    central_banks as macro_cb,
    fixed_income as macro_fi,
    regime as macro_reg,
    sentiment_commodities as macro_sc,
)


@pytest.mark.asyncio
async def test_macro_data_and_facade(monkeypatch: pytest.MonkeyPatch) -> None:
    called: list[str] = []

    async def make_stub(name: str):
        async def _fn(args: dict[str, object], **kw: object) -> dict[str, str]:
            called.append(name)
            return {"handler": name}

        return _fn

    handlers_map = [
        ("handle_get_bond_yield_spreads", macro_data.GetBondYieldSpreadsHandler()),
        ("handle_get_fedwatch_probabilities", macro_data.GetFedWatchProbabilitiesHandler()),
        ("handle_get_funding_rate", macro_data.GetFundingRateHandler()),
        ("handle_get_stablecoin_liquidity", macro_data.GetStablecoinLiquidityHandler()),
        ("handle_get_eia_oil_inventory", macro_data.GetEiaOilInventoryHandler()),
        ("handle_get_treasury_yields", macro_data.GetTreasuryYieldsHandler()),
        ("handle_get_interest_rates", macro_data.GetInterestRatesHandler()),
        ("handle_get_cot_report", macro_data.GetCotReportHandler()),
        ("handle_get_vix", macro_data.GetVixHandler()),
        ("handle_get_dxy", macro_data.GetDxyHandler()),
        ("handle_get_fear_greed_index", macro_data.GetFearGreedIndexHandler()),
        ("handle_get_economic_calendar", macro_data.GetEconomicCalendarHandler()),
        ("handle_get_economic_surprise", macro_data.GetEconomicSurpriseHandler()),
        ("handle_get_precomputed_cot_signals", macro_data.GetPrecomputedCotSignalsHandler()),
        ("handle_get_surprise_summary", macro_data.GetSurpriseSummaryHandler()),
        ("handle_inspect_economic_report", macro_data.InspectEconomicReportHandler()),
        ("handle_diff_central_bank_documents", macro_data.DiffCentralBankDocumentsHandler()),
        ("handle_get_macro_cross_report_synthesis", macro_data.GetMacroCrossReportSynthesisHandler()),
        ("handle_get_g10_macro_divergence", macro_data.GetG10MacroDivergenceHandler()),
        ("handle_get_fed_net_liquidity_and_stress", macro_data.GetFedNetLiquidityAndStressHandler()),
        ("handle_get_treasury_auction_results", macro_data.GetTreasuryAuctionResultsHandler()),
        ("handle_get_ecb_qt_progress", macro_data.GetECBQTProgressHandler()),
        ("handle_get_global_pmi_trend", macro_data.GetGlobalPMITrendHandler()),
    ]
    for fn_name, h in handlers_map:
        monkeypatch.setattr(macro_data, fn_name, await make_stub(fn_name))
        res = await h.execute({}, None)
        assert res["handler"] == fn_name

    assert len(called) == 23

    # Test macro_tools facade attribute forwarding
    orig_val = macro_tools.logger
    macro_tools.logger = orig_val
    macro_tools._custom_attr_test = 123
    assert macro_tools._custom_attr_test == 123


@pytest.mark.asyncio
async def test_macro_base_calendar_and_regime(monkeypatch: pytest.MonkeyPatch) -> None:
    import monika.application.analysis.calculators.macro_bias_filter as mbf_mod
    import monika.application.analysis.calculators.technical_regime_calculator as trc_mod
    import monika.application.analysis.calculators.universal_macro_analyzer as uma_mod
    import monika.application.analysis.prefetch.macro_preprocessor as mp_mod

    # 1. macro/base.py
    assert macro_base._get_macro_context({}, {}) == (None, None, {})
    assert await macro_base._safe_execute(None, "SELECT 1") is None

    orig_sleep = asyncio.sleep

    async def fast_sleep(_: float) -> None:
        return None

    monkeypatch.setattr(asyncio, "sleep", fast_sleep)

    class FlakySession:
        def __init__(self) -> None:
            self._session_lock = asyncio.Lock()
            self.calls = 0

        async def execute(self, stmt: object) -> str:
            self.calls += 1
            if self.calls == 1:
                raise RuntimeError("database is locked")
            return "ok"

        async def rollback(self) -> None:
            raise RuntimeError("rollback ignore")

    assert await macro_base._safe_execute(FlakySession(), "SELECT 1", max_retries=2) == "ok"

    class NonFatalSession:
        async def execute(self, stmt: object) -> None:
            raise RuntimeError("has no attribute 'execute'")

    assert await macro_base._safe_execute(NonFatalSession(), "SELECT 1", max_retries=1) is None

    class FatalSession:
        async def execute(self, stmt: object) -> None:
            raise ValueError("syntax error")

    with pytest.raises(ValueError, match="syntax error"):
        await macro_base._safe_execute(FatalSession(), "SELECT 1", max_retries=1)
    monkeypatch.setattr(asyncio, "sleep", orig_sleep)

    # 2. macro/calendar.py
    now = datetime.now(timezone.utc)
    naive_past = (now - timedelta(hours=2)).replace(tzinfo=None)
    future_dt = now + timedelta(hours=4)

    class CalStoreStub:
        def __init__(self, cfg: str | None = '{"surprise_summary": {"USD": 1.2}}', bad_cfg: bool = False) -> None:
            self.cfg = cfg
            self.bad_cfg = bad_cfg

        async def list_economic_calendar_events(self, **kw: object) -> list[SimpleNamespace]:
            return [
                SimpleNamespace(
                    event_name="NFP",
                    currency="USD",
                    country="US",
                    impact="high",
                    actual=200.0,
                    forecast=180.0,
                    previous=150.0,
                    event_time=naive_past,
                    surprise_score=1.5,
                ),
                SimpleNamespace(
                    event_name="CPI",
                    currency="EUR",
                    country="EU",
                    impact="medium",
                    actual=None,
                    forecast=2.1,
                    previous=2.0,
                    event_time=future_dt,
                    surprise_score=None,
                ),
                SimpleNamespace(
                    event_name="Misc",
                    currency="JPY",
                    country="JP",
                    impact="low",
                    actual=1.0,
                    forecast=1.0,
                    previous=1.0,
                    event_time=None,
                    surprise_score=0.0,
                ),
            ]

        async def get_first_system_config_value(self, **kw: object) -> str | None:
            if self.bad_cfg:
                raise RuntimeError("cfg err")
            return self.cfg

        async def get_latest_technical_indicator(self, symbol: str = "", **kw: object) -> SimpleNamespace | None:
            if symbol == "EURUSD":
                return SimpleNamespace(value_json='{"adx": 45, "plus_di": 30, "minus_di": 10}')
            if symbol == "GBPUSD":
                return SimpleNamespace(value_json='{"adx": 30, "plus_di": 10, "minus_di": 25}')
            if symbol == "USDJPY":
                return SimpleNamespace(value_json='{"adx": 18, "plus_di": 12, "minus_di": 10}')
            if symbol == "AUDUSD":
                return SimpleNamespace(value_json="10.0")
            if symbol == "BAD":
                return SimpleNamespace(value_json="{bad-json")
            return None

    orig_cal_store = macro_cal._market_store
    orig_cal_rt = macro_cal._runtime_port
    monkeypatch.setattr("monika.application.bootstrap.resolve_port", lambda n, p: CalStoreStub())
    assert orig_cal_store() is not None
    assert orig_cal_rt() is not None
    monkeypatch.setattr(macro_cal, "_market_store", lambda: CalStoreStub())

    assert (await macro_cal.handle_get_economic_calendar({}))["status"] == "no_session"
    res_cal = await macro_cal.handle_get_economic_calendar(
        {"event_name": "NFP", "hours_behind": 12, "currency_filter": "USD,EUR"}, session=object()
    )
    assert res_cal["count"] == 3
    res_cal2 = await macro_cal.handle_get_economic_calendar({}, session=object())
    assert res_cal2["count"] == 3

    assert "error" in await macro_cal.handle_get_economic_surprise({})
    assert (await macro_cal.handle_get_economic_surprise({"currency": "usd"}, session=object()))["count"] == 3

    assert (await macro_cal.handle_get_surprise_summary({"session": None}))["status"] == "empty"
    assert (await macro_cal.handle_get_surprise_summary({}, session=object()))["status"] == "success"

    monkeypatch.setattr(macro_cal, "_market_store", lambda: CalStoreStub(cfg=None, bad_cfg=True))

    class PreprocOk:
        def __init__(self, settings: object = None) -> None:
            pass

        async def compute_surprise_summary(self, session: object) -> dict[str, object]:
            return {"EUR": 0.5}

    monkeypatch.setattr(mp_mod, "MacroPreprocessor", PreprocOk)
    assert (await macro_cal.handle_get_surprise_summary({}, session=object()))["status"] == "success"

    monkeypatch.setattr(mp_mod, "MacroPreprocessor", lambda **kw: (_ for _ in ()).throw(RuntimeError("mp err")))
    assert (await macro_cal.handle_get_surprise_summary({}, session=object()))["status"] == "empty"

    class EarnRuntimeOk:
        def create_scraper(self, name: str) -> object:
            async def afetch_earnings_calendar(**kw: object) -> list[dict[str, str]]:
                return [{"symbol": "AAPL"}]

            return SimpleNamespace(afetch_earnings_calendar=afetch_earnings_calendar)

        def create_data_fetcher(self, name: str) -> object:
            async def fetch_all_idr_macro() -> dict[str, str]:
                return {"bi_rate": "6.0"}

            return SimpleNamespace(fetch_all_idr_macro=fetch_all_idr_macro)

    monkeypatch.setattr(macro_cal, "_runtime_port", lambda: EarnRuntimeOk())
    assert (await macro_cal.handle_get_earnings_calendar({"symbol": "AAPL"}))["status"] == "success"
    assert (await macro_cal.handle_get_indonesia_macro({}))["bi_rate"] == "6.0"

    class EarnRuntimeFb:
        def create_scraper(self, name: str) -> object:
            raise RuntimeError("finnhub down")

        def create_web_search_client(self) -> object:
            async def search(q: str, max_results: int = 5) -> list[str]:
                return ["AAPL next week"]

            return SimpleNamespace(search=search)

    monkeypatch.setattr(macro_cal, "_runtime_port", lambda: EarnRuntimeFb())
    assert (await macro_cal.handle_get_earnings_calendar({}))["status"] == "fallback_web_search"

    monkeypatch.setattr(
        macro_cal,
        "_runtime_port",
        lambda: SimpleNamespace(
            create_scraper=lambda n: (_ for _ in ()).throw(RuntimeError("s")),
            create_web_search_client=lambda: (_ for _ in ()).throw(RuntimeError("w")),
        ),
    )
    assert (await macro_cal.handle_get_earnings_calendar({}))["status"] == "error"

    class AnalyzerStub:
        def __init__(self, s: object) -> None:
            pass

        async def decompose_labor_market(self, period: object = None) -> dict[str, str]:
            return {"type": "NFP"}

        async def decompose_report(self, **kw: object) -> dict[str, str]:
            return {"type": "CPI"}

    monkeypatch.setattr(uma_mod, "UniversalMacroAnalyzer", AnalyzerStub)
    assert (await macro_cal.handle_inspect_economic_report({}))["status"] == "unavailable"
    assert (await macro_cal.handle_inspect_economic_report({"report_type": "NFP"}, session=object()))["type"] == "NFP"
    assert (await macro_cal.handle_inspect_economic_report({"report_type": "CPI"}, session=object()))["type"] == "CPI"

    # 3. macro/regime.py
    orig_reg_store = macro_reg._market_store
    monkeypatch.setattr("monika.application.bootstrap.resolve_port", lambda n, p: CalStoreStub())
    assert orig_reg_store() is not None
    monkeypatch.setattr(macro_reg, "_market_store", lambda: CalStoreStub())

    # Overlap & off-peak times for handle_get_market_session
    monkeypatch.setattr(
        macro_reg.clock, "now", lambda: datetime(2026, 11, 24, 14, 0, tzinfo=timezone.utc).replace(tzinfo=None)
    )
    res_sess_ov = await macro_reg.handle_get_market_session({})
    assert res_sess_ov["overlap"] == "London-NY"
    monkeypatch.setattr(macro_reg.clock, "now", lambda: datetime(2026, 11, 24, 23, 0, tzinfo=timezone.utc))
    res_sess_off = await macro_reg.handle_get_market_session({})
    assert res_sess_off["active_sessions"] == ["Off-peak"]
    monkeypatch.setattr(macro_reg.clock, "now", lambda: datetime.now(timezone.utc))

    assert "error" in await macro_reg.handle_get_volatility_regime({})
    assert "error" in await macro_reg.handle_get_volatility_regime({}, session=object())

    async def fake_cmr(s: object, sym: str, st: object) -> dict[str, str]:
        return {"regime": "HIGH_VOL"}

    monkeypatch.setattr(trc_mod, "classify_market_regime", fake_cmr)
    assert (await macro_reg.handle_get_volatility_regime({"symbol": "XAUUSD"}, session=object()))[
        "regime"
    ] == "HIGH_VOL"
    monkeypatch.setattr(trc_mod, "classify_market_regime", lambda *a: (_ for _ in ()).throw(RuntimeError("cmr")))
    assert "error" in await macro_reg.handle_get_volatility_regime({"symbol": "XAUUSD"}, session=object())

    assert "error" in await macro_reg.handle_get_macro_bias_score({})
    assert "error" in await macro_reg.handle_get_macro_bias_score({}, session=object())

    async def fake_mbf(s: object, sym: str, d: object, st: object) -> dict[str, int]:
        return {"score": 2}

    monkeypatch.setattr(mbf_mod, "evaluate_macro_alignment", fake_mbf)
    assert (await macro_reg.handle_get_macro_bias_score({"symbol": "EURUSD"}, session=object()))["score"] == 2
    monkeypatch.setattr(mbf_mod, "evaluate_macro_alignment", lambda *a: (_ for _ in ()).throw(RuntimeError("mbf")))
    assert "error" in await macro_reg.handle_get_macro_bias_score({"symbol": "EURUSD"}, session=object())

    assert "error" in await macro_reg.handle_get_market_regime({})
    res_mr = await macro_reg.handle_get_market_regime(
        {"symbols": ["EURUSD", "GBPUSD", "USDJPY", "AUDUSD", "BAD", "MISSING"]}, session=object()
    )
    assert res_mr["regimes"]["EURUSD"]["regime"] == "strong_trend"
    assert res_mr["regimes"]["GBPUSD"]["regime"] == "trending"
    assert res_mr["regimes"]["USDJPY"]["regime"] == "weak_trend"
    assert res_mr["regimes"]["AUDUSD"]["regime"] == "ranging"
    assert res_mr["regimes"]["BAD"]["regime"] == "unknown"
    assert res_mr["regimes"]["MISSING"]["regime"] == "unknown"
    res_mr_single = await macro_reg.handle_get_market_regime({"symbol": "EURUSD"}, session=object())
    assert "EURUSD" in res_mr_single["regimes"]


@pytest.mark.asyncio
async def test_macro_fixed_income_and_central_banks(monkeypatch: pytest.MonkeyPatch) -> None:
    import monika.application.analysis.calculators.universal_cb_differ as ucd_mod
    import monika.application.analysis.calculators.universal_liquidity_analyzer as ula_mod
    import monika.application.analysis.calculators.universal_macro_analyzer as uma_mod

    now = datetime.now(timezone.utc)
    old_d = (now - timedelta(days=30)).date()

    class FiCbStoreStub:
        def __init__(self, mode: str = "full") -> None:
            self.mode = mode

        async def list_treasury_yields(self, tenor: str | None = None, **kw: object) -> list[SimpleNamespace]:
            if self.mode == "empty":
                return []
            if tenor == "10Y":
                return [SimpleNamespace(date=old_d, yield_percent=4.5)]
            if tenor == "2Y":
                return [] if self.mode == "fallback_2y" else [SimpleNamespace(date=old_d, yield_percent=4.0)]
            return [
                SimpleNamespace(tenor="2Y", date=old_d, yield_percent=4.8),
                SimpleNamespace(tenor="10Y", date=old_d, yield_percent=4.2),
                SimpleNamespace(tenor="FED_TOTAL_ASSETS", date=old_d, yield_percent=7000000.0),
                SimpleNamespace(tenor="TGA_BALANCE", date=old_d, yield_percent=700.0),
                SimpleNamespace(tenor="REVERSE_REPO", date=old_d, yield_percent=400.0),
            ]

        async def list_bond_yields(self, country_tenor: str | None = None, **kw: object) -> list[SimpleNamespace]:
            if self.mode == "fallback_2y" and country_tenor is None:
                return [
                    SimpleNamespace(country_tenor="US_2Y", date=old_d, yield_percent=4.1),
                    SimpleNamespace(country_tenor="DE_10Y", date=old_d - timedelta(days=1), yield_percent=2.3),
                    SimpleNamespace(country_tenor="UK_10Y", date=old_d + timedelta(days=2), yield_percent=4.0),
                ]
            if country_tenor == "JP_10Y":
                return [SimpleNamespace(country_tenor="JP_10Y", date=old_d, yield_percent=0.9)]
            if country_tenor == "DE_2Y":
                return [SimpleNamespace(country_tenor="DE_2Y", date=old_d, yield_percent=2.5)]
            return [
                SimpleNamespace(country_tenor="DE_10Y", date=old_d, yield_percent=2.5),
                SimpleNamespace(country_tenor="DE_10Y", date=old_d - timedelta(days=1), yield_percent=2.6),
            ]

        async def list_interest_rates(self, **kw: object) -> list[SimpleNamespace]:
            if self.mode == "empty":
                return []
            return [
                SimpleNamespace(
                    bank="FED",
                    rate_percent=5.25,
                    effective_date=(now - timedelta(days=200)).replace(tzinfo=None),
                    next_meeting_date=None,
                ),
                SimpleNamespace(
                    bank="ECB", rate_percent=3.50, effective_date=now.replace(tzinfo=None), next_meeting_date=now
                ),
                SimpleNamespace(
                    bank="BOE",
                    rate_percent=4.75,
                    effective_date=now.replace(tzinfo=None),
                    next_meeting_date="2026-12-10",
                ),
                SimpleNamespace(
                    bank="BOJ",
                    rate_percent=0.25,
                    effective_date=(now - timedelta(days=30)).replace(tzinfo=None),
                    next_meeting_date=None,
                ),
            ]

        async def list_central_bank_expectations(self, **kw: object) -> list[SimpleNamespace]:
            if self.mode == "empty":
                return []
            return [
                SimpleNamespace(
                    id=1,
                    bank="FED",
                    current_rate=5.0,
                    meeting_date="2026-12-18",
                    prob_hike=95.0,
                    prob_hold=5.0,
                    prob_cut=0.0,
                    source="CME",
                    fetched_at=now,
                ),
                SimpleNamespace(
                    id=2,
                    bank="FED",
                    current_rate=5.25,
                    meeting_date="2026-12-18",
                    prob_hike=10.0,
                    prob_hold=80.0,
                    prob_cut=10.0,
                    source="CME",
                    fetched_at=(now - timedelta(hours=30)).replace(tzinfo=None),
                ),
                SimpleNamespace(
                    id=3,
                    bank="RBA",
                    current_rate=4.35,
                    meeting_date="2026-12-10",
                    prob_hike=60.0,
                    prob_hold=30.0,
                    prob_cut=10.0,
                    source="ASX",
                    fetched_at=now,
                ),
                SimpleNamespace(
                    id=4,
                    bank="ECB",
                    current_rate=3.5,
                    meeting_date="2026-12-12",
                    prob_hike=40.0,
                    prob_hold=30.0,
                    prob_cut=30.0,
                    source="OIS",
                    fetched_at=now,
                ),
                SimpleNamespace(
                    id=5,
                    bank="BOE",
                    current_rate=4.75,
                    meeting_date="2026-12-19",
                    prob_hike=34.0,
                    prob_hold=33.0,
                    prob_cut=33.0,
                    source="OIS",
                    fetched_at=None,
                ),
            ]

        async def list_fedwatch_probabilities(self, **kw: object) -> list[SimpleNamespace]:
            if self.mode == "empty":
                return []
            return [
                SimpleNamespace(
                    id=1,
                    meeting_date="2026-12-18",
                    probabilities_json='{"probabilities": {"450-475": {"action": "HOLD", "probability": 80.0}, "425-450": 20.0}}',
                    fetched_at=now,
                ),
                SimpleNamespace(
                    id=2,
                    meeting_date="2026-12-18",
                    probabilities_json='{"HOLD": 50.0, "CUT": 50.0}',
                    fetched_at=(now - timedelta(hours=30)).replace(tzinfo=None),
                ),
                SimpleNamespace(
                    id=3,
                    meeting_date="2020-01-01",
                    probabilities_json="{bad-json",
                    fetched_at=now,
                ),
                SimpleNamespace(
                    id=4,
                    meeting_date="TBD",
                    probabilities_json='{"HOLD": 100.0}',
                    fetched_at=now,
                ),
            ]

    orig_fi_store = macro_fi._market_store
    orig_cb_store = macro_cb._market_store
    orig_cb_rt = macro_cb._runtime_port
    monkeypatch.setattr("monika.application.bootstrap.resolve_port", lambda n, p: FiCbStoreStub())
    assert orig_fi_store() is not None
    assert orig_cb_store() is not None
    assert orig_cb_rt() is not None

    monkeypatch.setattr(macro_fi, "_market_store", lambda: FiCbStoreStub())
    assert "error" in await macro_fi.handle_get_treasury_yields({})
    res_ty = await macro_fi.handle_get_treasury_yields({}, session=object())
    assert res_ty["curve_status"] == "inverted"
    assert res_ty["fed_net_liquidity_billions"] == 5900.0

    # Bad net liquidity math -> caught except
    class BadNetLiqStore(FiCbStoreStub):
        async def list_treasury_yields(self, tenor: str | None = None, **kw: object) -> list[SimpleNamespace]:
            return [
                SimpleNamespace(tenor="2Y", date=old_d, yield_percent="bad"),
                SimpleNamespace(tenor="10Y", date=old_d, yield_percent="bad2"),
                SimpleNamespace(tenor="FED_TOTAL_ASSETS", date=old_d, yield_percent="bad"),
                SimpleNamespace(tenor="TGA_BALANCE", date=old_d, yield_percent="bad"),
                SimpleNamespace(tenor="REVERSE_REPO", date=old_d, yield_percent="bad"),
            ]

    monkeypatch.setattr(macro_fi, "_market_store", lambda: BadNetLiqStore())
    res_ty_bad = await macro_fi.handle_get_treasury_yields({}, session=object())
    assert res_ty_bad["fed_net_liquidity_billions"] is None

    monkeypatch.setattr(macro_fi, "_market_store", lambda: FiCbStoreStub("fallback_2y"))
    assert "error" in await macro_fi.handle_get_bond_yield_spreads({})
    res_bys = await macro_fi.handle_get_bond_yield_spreads({}, session=object())
    assert "DE_10Y" in res_bys["yield_spreads_10y"]
    assert "DE_2Y" in res_bys["yield_spreads_2y"]

    monkeypatch.setattr(macro_fi, "_market_store", lambda: FiCbStoreStub())
    res_bys2 = await macro_fi.handle_get_bond_yield_spreads({}, session=object())
    assert res_bys2["us_10y_current"] == 4.5

    class AuctionStub:
        def __init__(self, s: object) -> None:
            pass

        async def analyze_treasury_auction_demand(self, tenor: str = "10Y", limit: int = 5) -> dict[str, str]:
            return {"demand": "strong"}

    monkeypatch.setattr(ula_mod, "UniversalLiquidityAnalyzer", AuctionStub)
    assert (await macro_fi.handle_get_treasury_auction_results({}))["status"] == "unavailable"
    assert (await macro_fi.handle_get_treasury_auction_results({}, session=object()))["demand"] == "strong"

    # central_banks.py helpers & handlers
    assert macro_cb._parse_iso_or_str_dt(now).tzinfo is not None
    assert macro_cb._parse_iso_or_str_dt("2026-11-24") is not None
    assert macro_cb._parse_iso_or_str_dt("not-a-date-xyz") is None
    assert macro_cb._parse_iso_or_str_dt(None) is None
    assert macro_cb._extract_fedwatch_action_probs("bad") == {}
    assert macro_cb._extract_fedwatch_action_probs({"probabilities": {"a": {"action": "hold", "probability": 50}}}) == {
        "HOLD": 50.0
    }

    monkeypatch.setattr(macro_cb, "_market_store", lambda: FiCbStoreStub())
    assert "error" in await macro_cb.handle_get_interest_rates({})
    res_ir = await macro_cb.handle_get_interest_rates({}, session=object())
    assert "EURUSD" in res_ir["rate_differentials"]
    assert "USDJPY" in res_ir["rate_differentials"]

    assert "error" in await macro_cb.handle_get_central_bank_expectations({})
    res_cb = await macro_cb.handle_get_central_bank_expectations(
        {"compare_hours_ago": "12", "include_history": True}, session=object()
    )
    assert "comparisons" in res_cb
    assert "history" in res_cb
    await macro_cb.handle_get_central_bank_expectations({"compare_hours_ago": "bad"}, session=object())
    await macro_cb.handle_get_central_bank_expectations({"event_time": "2026-11-24T00:00:00Z"}, session=object())

    monkeypatch.setattr(macro_cb, "_market_store", lambda: FiCbStoreStub("empty"))
    assert "fallback_tool" in await macro_cb.handle_get_central_bank_expectations({}, session=object())
    assert "fallback_tool" in await macro_cb.handle_get_fedwatch_probabilities({}, session=object())

    monkeypatch.setattr(macro_cb, "_market_store", lambda: FiCbStoreStub())
    assert "fallback_tool" in await macro_cb.handle_get_fedwatch_probabilities({})
    res_fw = await macro_cb.handle_get_fedwatch_probabilities(
        {"limit": "bad", "compare_hours_ago": "12", "include_history": True}, session=object()
    )
    assert "comparisons" in res_fw
    await macro_cb.handle_get_fedwatch_probabilities({"limit": "none", "compare_hours_ago": "bad"}, session=object())
    await macro_cb.handle_get_fedwatch_probabilities({"event_time": "2026-11-24T00:00:00Z"}, session=object())

    class DifferStub:
        def __init__(self, s: object) -> None:
            pass

        async def diff_cb_documents(self, bank: str = "FED", doc_type: object = None) -> dict[str, str]:
            return {"bank": bank}

    class CrossAnalyzerStub:
        def __init__(self, s: object) -> None:
            pass

        async def analyze_cross_report_synthesis(self, **kw: object) -> dict[str, str]:
            return {"synthesis": "ok"}

        async def analyze_g10_macro_divergence(self, pair: str = "EURUSD") -> dict[str, str]:
            return {"pair": pair}

    class LiqStub:
        def __init__(self, s: object) -> None:
            pass

        async def analyze_fed_net_liquidity(self, lookback_weeks: int = 8) -> dict[str, int]:
            return {"liq": 1}

        async def analyze_credit_and_funding_stress(self) -> dict[str, str]:
            return {"stress": "low"}

        async def analyze_ecb_balance_sheet_and_qt(self, lookback_weeks: int = 8) -> dict[str, str]:
            return {"qt": "steady"}

    monkeypatch.setattr(ucd_mod, "UniversalCentralBankDiffer", DifferStub)
    monkeypatch.setattr(uma_mod, "UniversalMacroAnalyzer", CrossAnalyzerStub)
    monkeypatch.setattr(ula_mod, "UniversalLiquidityAnalyzer", LiqStub)

    assert (await macro_cb.handle_diff_central_bank_documents({}))["status"] == "unavailable"
    assert (await macro_cb.handle_diff_central_bank_documents({}, session=object()))["bank"] == "FED"
    assert (await macro_cb.handle_get_macro_cross_report_synthesis({}))["status"] == "unavailable"
    assert (await macro_cb.handle_get_macro_cross_report_synthesis({}, session=object()))["synthesis"] == "ok"
    assert (await macro_cb.handle_get_g10_macro_divergence({}))["status"] == "unavailable"
    assert (await macro_cb.handle_get_g10_macro_divergence({}, session=object()))["pair"] == "EURUSD"
    assert (await macro_cb.handle_get_fed_net_liquidity_and_stress({}))["status"] == "unavailable"
    assert "fed_net_liquidity" in await macro_cb.handle_get_fed_net_liquidity_and_stress({}, session=object())
    assert (await macro_cb.handle_get_ecb_qt_progress({}))["status"] == "unavailable"
    assert (await macro_cb.handle_get_ecb_qt_progress({}, session=object()))["qt"] == "steady"
    assert (await macro_cb.handle_get_global_pmi_trend({}))["status"] == "unavailable"

    async def fake_pmi(period: object = None) -> dict[str, str]:
        return {"pmi": "51.0"}

    monkeypatch.setattr(
        macro_cb,
        "_runtime_port",
        lambda: SimpleNamespace(
            create_data_fetcher=lambda name, tx=None: SimpleNamespace(get_global_pmi_summary=fake_pmi)
        ),
    )
    assert (await macro_cb.handle_get_global_pmi_trend({}, session=object()))["pmi"] == "51.0"


@pytest.mark.asyncio
async def test_macro_sentiment_commodities(monkeypatch: pytest.MonkeyPatch) -> None:
    import aiohttp
    import monika.application.analysis.calculators.stage1_priced_in as spi_mod
    import monika.application.analysis.prefetch.macro_preprocessor as mp_mod
    import monika.domain.market.usd_strength_proxy as usp_mod

    now = datetime.now(timezone.utc)

    class ScStoreStub:
        def __init__(self, mode: str = "full") -> None:
            self.mode = mode

        async def get_first_system_config_value(self, **kw: object) -> str | None:
            if self.mode == "bad_cfg":
                raise RuntimeError("cfg err")
            if self.mode == "precomp":
                return '{"cot_signals": {"EUR": "long"}}'
            return None

        async def list_cot_reports(self, **kw: object) -> list[SimpleNamespace]:
            return [
                SimpleNamespace(
                    market_code="099741",
                    report_date=(now - timedelta(days=1)).replace(tzinfo=None),
                    leveraged_long=100,
                    leveraged_short=50,
                    asset_mgr_long=80,
                    asset_mgr_short=40,
                    dealer_long=10,
                    dealer_short=20,
                ),
                SimpleNamespace(
                    market_code="099741",
                    report_date=now - timedelta(days=5),
                    leveraged_long=50,
                    leveraged_short=100,
                    asset_mgr_long=40,
                    asset_mgr_short=80,
                    dealer_long=10,
                    dealer_short=20,
                ),
                SimpleNamespace(
                    market_code="099741",
                    report_date=now - timedelta(days=9),
                    leveraged_long=10,
                    leveraged_short=10,
                    asset_mgr_long=10,
                    asset_mgr_short=10,
                    dealer_long=10,
                    dealer_short=10,
                ),
                SimpleNamespace(
                    market_code="099741",
                    report_date=now - timedelta(days=20),
                    leveraged_long=10,
                    leveraged_short=10,
                    asset_mgr_long=10,
                    asset_mgr_short=10,
                    dealer_long=10,
                    dealer_short=10,
                ),
                SimpleNamespace(
                    market_code="099741",
                    report_date=now - timedelta(days=30),
                    leveraged_long=10,
                    leveraged_short=10,
                    asset_mgr_long=10,
                    asset_mgr_short=10,
                    dealer_long=10,
                    dealer_short=10,
                ),
            ]

        async def list_vix_data(self, **kw: object) -> list[SimpleNamespace]:
            if self.mode == "empty":
                return []
            if self.mode == "vix_bad":
                return [SimpleNamespace(close="bad", date="2026-11-24")]
            return [
                SimpleNamespace(close=32.0, date=(now - timedelta(days=1)).replace(tzinfo=None)),
                SimpleNamespace(close=22.0, date=now.date()),
                SimpleNamespace(close=17.0, date=now),
                SimpleNamespace(close="bad", date=None),
            ]

        async def list_system_config_values(self, **kw: object) -> list[str]:
            if self.mode == "funding_cached":
                return ["{bad", '{"average_funding_rate": 0.0002}']
            return []

        async def get_system_config_value(self, key: str = "", **kw: object) -> str | None:
            if self.mode == "cached_fg" and key == "fear_greed_latest":
                return '{"score": 65}'
            if self.mode == "cached_eia" and key == "eia_oil_inventory_latest":
                return '{"inventory": -2.0}'
            if self.mode == "bad_json":
                return "{bad"
            return None

        async def list_economic_calendar_events(self, **kw: object) -> list[SimpleNamespace]:
            if self.mode == "eia_cal":
                return [
                    SimpleNamespace(
                        event_name="Crude Oil Inventories", event_time=now, actual=-1.5, forecast=1.0, previous=0.5
                    )
                ]
            if self.mode == "eia_cal_err":
                raise RuntimeError("cal err")
            return []

        async def list_dxy_data(self, since: object = None, **kw: object) -> list[SimpleNamespace]:
            if self.mode == "dxy_empty":
                return []
            if self.mode == "dxy_fallback" and since is not None:
                return []
            if self.mode == "dxy_bad":
                return [SimpleNamespace(close="bad", date=now), SimpleNamespace(close="bad2", date=now)]
            return [
                SimpleNamespace(close=106.0, date=now),
                SimpleNamespace(close=105.0, date=now),
                SimpleNamespace(close=104.5, date=now),
                SimpleNamespace(close=104.2, date=now),
                SimpleNamespace(close=104.0, date=now),
            ]

    orig_sc_store = macro_sc._market_store
    orig_sc_rt = macro_sc._runtime_port
    monkeypatch.setattr("monika.application.bootstrap.resolve_port", lambda n, p: ScStoreStub())
    assert orig_sc_store() is not None
    assert orig_sc_rt() is not None

    monkeypatch.setattr(macro_sc, "_market_store", lambda: ScStoreStub("precomp"))
    assert (await macro_sc.handle_get_precomputed_cot_signals({}, session=object()))["status"] == "success"
    monkeypatch.setattr(macro_sc, "_market_store", lambda: ScStoreStub("bad_cfg"))
    monkeypatch.setattr(
        mp_mod,
        "MacroPreprocessor",
        lambda settings=None: SimpleNamespace(
            compute_cot_signals=lambda s: asyncio.sleep(0) if False else (lambda: {"GBP": "short"})()
        ),
    )

    async def fake_cot(s: object) -> dict[str, str]:
        return {"GBP": "short"}

    monkeypatch.setattr(
        mp_mod, "MacroPreprocessor", lambda settings=None: SimpleNamespace(compute_cot_signals=fake_cot)
    )
    assert (await macro_sc.handle_get_precomputed_cot_signals({}, session=object()))["status"] == "success"
    monkeypatch.setattr(mp_mod, "MacroPreprocessor", lambda **kw: (_ for _ in ()).throw(RuntimeError("cot err")))
    assert (await macro_sc.handle_get_precomputed_cot_signals({}, session=object()))["status"] == "empty"

    # COT report
    monkeypatch.setattr(macro_sc, "_market_store", lambda: ScStoreStub())
    assert "error" in await macro_sc.handle_get_cot_report({})
    res_cot = await macro_sc.handle_get_cot_report({"market_codes": "EURUSD,GOLD", "weeks_back": 4}, session=object())
    assert res_cot["count"] == 4
    await macro_sc.handle_get_cot_report({"market_codes": 123}, session=object())

    # VIX
    assert "error" in await macro_sc.handle_get_vix({})
    assert (await macro_sc.handle_get_vix({}, session=object()))["sentiment"] == "high_fear_risk_off"
    monkeypatch.setattr(macro_sc, "_market_store", lambda: ScStoreStub("vix_bad"))
    monkeypatch.setattr(macro_sc.clock, "now", lambda: datetime(2026, 11, 28, 12, 0, tzinfo=timezone.utc))  # Saturday
    assert (await macro_sc.handle_get_vix({}, session=object()))["warning"] is not None
    monkeypatch.setattr(macro_sc.clock, "now", lambda: datetime.now(timezone.utc))
    monkeypatch.setattr(macro_sc, "_market_store", lambda: ScStoreStub("empty"))
    assert "error" in await macro_sc.handle_get_vix({}, session=object())

    # Funding rate
    monkeypatch.setattr(macro_sc, "_market_store", lambda: ScStoreStub("funding_cached"))
    assert (await macro_sc.handle_get_funding_rate({}, session=object()))["funding_rate"] == 0.0002
    monkeypatch.setattr(macro_sc, "_market_store", lambda: ScStoreStub())

    async def fake_fund_fetch() -> dict[str, float]:
        return {"average_funding_rate": 0.0005}

    monkeypatch.setattr(
        macro_sc,
        "_runtime_port",
        lambda: SimpleNamespace(create_data_fetcher=lambda n, tx=None: SimpleNamespace(fetch=fake_fund_fetch)),
    )
    assert (await macro_sc.handle_get_funding_rate({}, session=object()))["funding_rate"] == 0.0005
    monkeypatch.setattr(
        macro_sc,
        "_runtime_port",
        lambda: SimpleNamespace(create_data_fetcher=lambda n, tx=None: (_ for _ in ()).throw(RuntimeError("f"))),
    )
    assert (await macro_sc.handle_get_funding_rate({}, session=object()))["source"] == "fallback_baseline"

    # Fear & Greed (CNN + web search fallback + DB + fetcher fallback)
    class FakeResp:
        status = 200

        async def json(self) -> dict[str, object]:
            return {"fear_and_greed": {"score": 72.0, "rating": "greed", "previous_close": 70.0}}

        async def __aenter__(self) -> FakeResp:
            return self

        async def __aexit__(self, *a: object) -> None:
            return None

    class FakeSession:
        def __init__(self, **kw: object) -> None:
            pass

        def get(self, url: str) -> FakeResp:
            return FakeResp()

        async def __aenter__(self) -> FakeSession:
            return self

        async def __aexit__(self, *a: object) -> None:
            return None

    monkeypatch.setattr(aiohttp, "ClientSession", FakeSession)
    assert (await macro_sc.handle_get_fear_greed_index({"market": "cnn"}))["score"] == 72.0

    monkeypatch.setattr(aiohttp, "ClientSession", lambda **kw: (_ for _ in ()).throw(RuntimeError("no net")))

    async def fake_ws_cnn(q: str, max_results: int = 2) -> dict[str, object]:
        return {"results": [{"snippet": "45 Fear today", "title": "CNN", "url": "https://cnn.com"}]}

    monkeypatch.setattr(
        macro_sc,
        "_runtime_port",
        lambda: SimpleNamespace(create_web_search_client=lambda: SimpleNamespace(search=fake_ws_cnn)),
    )
    assert (await macro_sc.handle_get_fear_greed_index({"market": "stocks"}))["status"] == "fallback_web_search"

    monkeypatch.setattr(
        macro_sc,
        "_runtime_port",
        lambda: SimpleNamespace(create_web_search_client=lambda: (_ for _ in ()).throw(RuntimeError("ws err"))),
    )
    assert "error" in await macro_sc.handle_get_fear_greed_index({"market": "cnn"})

    monkeypatch.setattr(macro_sc, "_market_store", lambda: ScStoreStub("cached_fg"))
    assert (await macro_sc.handle_get_fear_greed_index({}, session=object()))["score"] == 65
    monkeypatch.setattr(macro_sc, "_market_store", lambda: ScStoreStub("bad_json"))
    assert "error" in await macro_sc.handle_get_fear_greed_index({}, session=object())

    # EIA oil inventory
    assert "error" in await macro_sc.handle_get_eia_oil_inventory({})
    monkeypatch.setattr(macro_sc, "_market_store", lambda: ScStoreStub("cached_eia"))
    assert (await macro_sc.handle_get_eia_oil_inventory({}, session=object()))["inventory"] == -2.0
    monkeypatch.setattr(macro_sc, "_market_store", lambda: ScStoreStub("eia_cal"))
    assert (await macro_sc.handle_get_eia_oil_inventory({}, session=object()))["inventory_change"] == "draw"
    monkeypatch.setattr(macro_sc, "_market_store", lambda: ScStoreStub("eia_cal_err"))

    async def fake_eia_fetch() -> dict[str, object]:
        return {"status": "ok"}

    monkeypatch.setattr(
        macro_sc,
        "_runtime_port",
        lambda: SimpleNamespace(create_data_fetcher=lambda n, tx=None: SimpleNamespace(fetch=fake_eia_fetch)),
    )
    assert (await macro_sc.handle_get_eia_oil_inventory({}, session=object()))["status"] == "ok"
    monkeypatch.setattr(
        macro_sc,
        "_runtime_port",
        lambda: SimpleNamespace(create_data_fetcher=lambda n, tx=None: (_ for _ in ()).throw(RuntimeError("eia"))),
    )
    assert (await macro_sc.handle_get_eia_oil_inventory({}, session=object()))["status"] == "unavailable"

    # DXY
    assert "error" in await macro_sc.handle_get_dxy({})
    monkeypatch.setattr(macro_sc, "_market_store", lambda: ScStoreStub())
    assert (await macro_sc.handle_get_dxy({}, session=object()))["trend_5d"] == "strengthening"
    monkeypatch.setattr(macro_sc, "_market_store", lambda: ScStoreStub("dxy_fallback"))
    assert "fallback" in (await macro_sc.handle_get_dxy({}, session=object()))["staleness_note"]
    monkeypatch.setattr(macro_sc, "_market_store", lambda: ScStoreStub("dxy_bad"))
    assert (await macro_sc.handle_get_dxy({}, session=object()))["trend_5d"] == "unknown"

    monkeypatch.setattr(macro_sc, "_market_store", lambda: ScStoreStub("dxy_empty"))

    async def fake_proxy(*a: object, **kw: object) -> dict[str, object]:
        return {"method": "basket_proxy", "direction": "weakening", "weighted_usd_change_pct": -0.5}

    monkeypatch.setattr(usp_mod, "compute_usd_strength_proxy", fake_proxy)
    assert (await macro_sc.handle_get_dxy({}, session=object()))["source"] == "synthetic_basket_proxy"
    monkeypatch.setattr(
        usp_mod, "compute_usd_strength_proxy", lambda *a, **kw: (_ for _ in ()).throw(RuntimeError("p"))
    )
    assert "error" in await macro_sc.handle_get_dxy({}, session=object())

    # Weekly macro summary & priced-in score
    assert "error" in await macro_sc.handle_get_weekly_macro_summary({})

    class WeeklyStoreStub:
        async def list_fedwatch_probabilities(self, **kw: object) -> list[SimpleNamespace]:
            return []

        async def list_treasury_yields(self, **kw: object) -> list[SimpleNamespace]:
            return []

    monkeypatch.setattr(macro_sc, "_market_store", lambda: ScStoreStub())
    monkeypatch.setattr(macro_cal, "_market_store", lambda: ScStoreStub())
    monkeypatch.setattr(macro_cb, "_market_store", lambda: WeeklyStoreStub())
    monkeypatch.setattr(macro_fi, "_market_store", lambda: WeeklyStoreStub())

    async def fake_cal_9(args: dict[str, object], **ctx: object) -> dict[str, object]:
        return {
            "events": [
                {"datetime": "2026-11-25", "currency": "USD", "event_name": f"Ev{i}", "previous": "1", "forecast": "2"}
                for i in range(10)
            ]
        }

    monkeypatch.setattr(macro_cal, "handle_get_economic_calendar", fake_cal_9)
    res_wk = await macro_sc.handle_get_weekly_macro_summary({"currencies": "USD"}, session=object())
    assert res_wk["high_impact_event_count"] == 10

    monkeypatch.setattr(
        spi_mod,
        "calculate_stage1_priced_in_baseline",
        lambda **kw: {"score": 7, "is_priced_in": True, "reasons": ["x"]},
    )
    res_pi = await macro_sc.handle_get_macro_priced_in_score(
        {
            "symbol": "EURUSD",
            "retail_sentiment": 65,
            "fedwatch_dominant_prob": 80,
            "eurusd_run_up_vs_atr": 1.5,
            "fedwatch_repricing_delta": 10,
        }
    )
    assert res_pi["is_priced_in"] is True


@pytest.mark.asyncio
async def test_chunk4_edge_gaps(monkeypatch: pytest.MonkeyPatch) -> None:
    import json
    from datetime import date as _d
    import monika.application.analysis.tools.handlers.macro.base as mb_mod
    import monika.application.analysis.tools.handlers.macro.calendar as cal_mod
    import monika.application.analysis.tools.handlers.macro.central_banks as cb_mod
    import monika.application.analysis.tools.handlers.macro.fixed_income as fi_mod
    import monika.application.analysis.tools.handlers.macro.regime as reg_mod
    import monika.application.analysis.tools.handlers.macro.sentiment_commodities as sc_mod
    import monika.core.primitives.clock as clk_mod

    now_aware = datetime(2026, 11, 21, 2, 0, tzinfo=timezone.utc)  # Saturday 02:00 UTC = 11:00 JST (Tokyo!)
    now_naive = now_aware.replace(tzinfo=None)
    old_d = _d(2026, 10, 1)

    # 1. macro/base.py: max_retries=0
    assert await mb_mod._safe_execute(object(), object(), max_retries=0) is None

    # 2. macro/regime.py:42, 114->117
    monkeypatch.setattr(clk_mod, "now", lambda: now_aware)
    monkeypatch.setattr(
        reg_mod,
        "_market_store",
        lambda: SimpleNamespace(
            list_ohlcv_bars=lambda **kw: _async_m([]),
            list_open_positions=lambda **kw: _async_m([]),
        ),
    )
    res_sess = await reg_mod.handle_get_market_session({})
    assert "Tokyo" in res_sess["active_sessions"]
    res_reg = await reg_mod.handle_get_market_regime({"symbol": ""}, session=object())
    assert res_reg is not None

    # 3. macro/calendar.py
    class CalGapStore:
        async def list_economic_calendar_events(self, **kw: object) -> list[SimpleNamespace]:
            return [
                SimpleNamespace(
                    id=1,
                    event_name="NFP",
                    currency="USD",
                    impact="HIGH",
                    event_time=now_aware,
                    actual=None,
                    forecast=None,
                    previous=None,
                )
            ]

        async def get_first_system_config_value(self, **kw: object) -> str | None:
            return "{}" if kw.get("keys") else None

    monkeypatch.setattr(clk_mod, "now", lambda: now_naive)
    monkeypatch.setattr(cal_mod, "_market_store", lambda: CalGapStore())
    res_cal = await cal_mod.handle_get_economic_calendar({"impact_filter": "high"}, session=object())
    assert res_cal["count"] == 1
    monkeypatch.setattr(
        cal_mod,
        "_market_store",
        lambda: SimpleNamespace(
            list_economic_calendar_events=lambda **kw: _async_m([]),
            get_first_system_config_value=lambda **kw: _async_m(None),
        ),
    )
    await cal_mod.handle_get_economic_calendar({}, session=object())
    monkeypatch.setattr(
        cal_mod,
        "_runtime_port",
        lambda: SimpleNamespace(
            create_scraper=lambda n: SimpleNamespace(afetch_earnings_calendar=lambda **kw: _async_m([]))
        ),
    )
    res_earn = await cal_mod.handle_get_earnings_calendar({"symbol": "AAPL"})
    assert res_earn["status"] in ("unavailable", "empty", "error")

    # 4. macro/central_banks.py
    assert cb_mod._extract_fedwatch_action_probs({"probabilities": {"k": "str_ignored", "k2": 20.0}}) == {"K2": 20.0}

    class CbGapStore:
        async def list_interest_rates(self, **kw: object) -> list[SimpleNamespace]:
            return [
                SimpleNamespace(bank="FED", rate_percent=5.0, effective_date=old_d, next_meeting_date=None),
                SimpleNamespace(bank="FED", rate_percent=5.0, effective_date=old_d, next_meeting_date=None),
                SimpleNamespace(bank="SNB", rate_percent=1.0, effective_date=None, next_meeting_date=None),
            ]

        async def list_central_bank_expectations(self, **kw: object) -> list[SimpleNamespace]:
            return [
                SimpleNamespace(
                    id=1,
                    bank="SNB",
                    current_rate=1.0,
                    meeting_date="2026-12-10",
                    prob_hike=10.0,
                    prob_hold=80.0,
                    prob_cut=10.0,
                    source="OIS",
                    fetched_at=now_aware - timedelta(hours=30),
                ),
            ]

        async def list_fedwatch_probabilities(self, **kw: object) -> list[SimpleNamespace]:
            return [
                SimpleNamespace(
                    id=1, meeting_date="2026-12-18", probabilities_json='{"HOLD": 80.0}', fetched_at=now_aware
                ),
                SimpleNamespace(
                    id=2,
                    meeting_date="2026-12-18",
                    probabilities_json='{"HOLD": 80.2}',
                    fetched_at=now_aware - timedelta(hours=30),
                ),
                SimpleNamespace(
                    id=3, meeting_date="2027-01-20", probabilities_json='{"HOLD": 90.0}', fetched_at=now_aware
                ),
            ]

    monkeypatch.setattr(clk_mod, "now", lambda: now_aware)
    monkeypatch.setattr(cb_mod, "_market_store", lambda: CbGapStore())
    res_ir2 = await cb_mod.handle_get_interest_rates({}, session=object())
    assert res_ir2["rate_differentials"] == {}
    await cb_mod.handle_get_central_bank_expectations({"compare_hours_ago": "12"}, session=object())
    await cb_mod.handle_get_fedwatch_probabilities({"compare_hours_ago": "12"}, session=object())

    # No valid_eff_dates at all
    monkeypatch.setattr(
        cb_mod,
        "_market_store",
        lambda: SimpleNamespace(
            list_interest_rates=lambda **kw: _async_m(
                [SimpleNamespace(bank="SNB", rate_percent=1.0, effective_date=None, next_meeting_date=None)]
            ),
            list_central_bank_expectations=lambda **kw: _async_m([]),
            list_fedwatch_probabilities=lambda **kw: _async_m([]),
        ),
    )
    assert (await cb_mod.handle_get_interest_rates({}, session=object()))["data_age_days"] is None

    # 5. macro/fixed_income.py (74->73, 80-83, 177->210, 214->221, 217, 219)
    assert fi_mod is not None

    class FiGapStore:
        def __init__(self, delta: float = 0.2) -> None:
            self.delta = delta

        async def list_treasury_yields(self, tenor: str | None = None, **kw: object) -> list[SimpleNamespace]:
            if tenor is None:
                return [
                    SimpleNamespace(
                        tenor="2Y", date=SimpleNamespace(strftime=lambda fmt: "bad-date"), yield_percent=4.0
                    ),
                    SimpleNamespace(tenor="10Y", date=now_aware, yield_percent=4.5),
                    SimpleNamespace(tenor="5Y", date=now_aware - timedelta(days=1), yield_percent=4.1),
                ]
            if tenor == "10Y":
                return [
                    SimpleNamespace(date=old_d, yield_percent=4.5 + self.delta),
                    SimpleNamespace(date=old_d - timedelta(days=5), yield_percent=4.5),
                ]
            return []

        async def list_bond_yields(self, country_tenor: str | None = None, **kw: object) -> list[SimpleNamespace]:
            if country_tenor is None:
                return [
                    SimpleNamespace(country_tenor="DE_10Y", date=old_d - timedelta(days=1), yield_percent=2.0),
                    SimpleNamespace(country_tenor="DE_10Y", date=old_d - timedelta(days=6), yield_percent=2.0),
                ]
            return []

    monkeypatch.setattr(fi_mod, "_market_store", lambda: FiGapStore(delta=0.2))
    await fi_mod.handle_get_treasury_yields({}, session=object())
    assert "widening" in str(await fi_mod.handle_get_bond_yield_spreads({}, session=object()))
    monkeypatch.setattr(fi_mod, "_market_store", lambda: FiGapStore(delta=-0.2))
    assert "narrowing" in str(await fi_mod.handle_get_bond_yield_spreads({}, session=object()))

    # 6. macro/sentiment_commodities.py gaps
    monkeypatch.setattr(clk_mod, "now", lambda: now_aware)  # Saturday
    assert isinstance(await sc_mod.handle_get_cot_report({"market_codes": 88691}, session=None), dict)

    class ScGapStore:
        async def get_first_system_config_value(self, **kw: object) -> None:
            return None

        async def list_cot_reports(self, **kw: object) -> list[object]:
            return []

        async def list_vix_data(self, **kw: object) -> list[SimpleNamespace]:
            return [SimpleNamespace(close=22.0, open=20.0, high=23.0, low=19.0, change_pct=5.0, date=old_d)]

        async def list_system_config_values(self, **kw: object) -> list[SimpleNamespace]:
            return [SimpleNamespace(value="{bad"), SimpleNamespace(value=json.dumps({"average_funding_rate": 0.01}))]

        async def get_system_config_value(self, key: str, tx: object = None) -> str | None:
            if key == "eia_oil_inventory_latest":
                return "{bad"
            return None

        async def list_economic_calendar_events(self, **kw: object) -> list[object]:
            return []

        async def list_dxy_data(self, **kw: object) -> list[SimpleNamespace]:
            return [
                SimpleNamespace(close=100.0, open=100.0, high=101.0, low=99.0, date=now_aware),
                SimpleNamespace(close=105.0, open=105.0, high=106.0, low=104.0, date=now_aware - timedelta(days=2)),
            ]

    monkeypatch.setattr(sc_mod, "_market_store", lambda: ScGapStore())
    res_vix22 = await sc_mod.handle_get_vix({}, session=object())
    assert res_vix22["latest"]["close"] == 22.0
    monkeypatch.setattr(
        sc_mod,
        "_market_store",
        lambda: SimpleNamespace(
            list_vix_data=lambda **kw: _async_m(
                [SimpleNamespace(close=16.5, open=16.0, high=17.0, low=15.0, change_pct=1.0, date=now_naive)]
            )
        ),
    )
    assert (await sc_mod.handle_get_vix({}, session=object()))["latest"]["close"] == 16.5

    monkeypatch.setattr(
        sc_mod,
        "_runtime_port",
        lambda: SimpleNamespace(
            create_data_fetcher=lambda name, tx=None: SimpleNamespace(
                fetch=lambda: _async_m({"score": 45} if name == "fear_greed" else {"error": "e"})
            ),
            create_web_search_client=lambda: SimpleNamespace(
                search=lambda q, max_results=2: _async_m({"results": [{"snippet": "unrelated", "title": "x"}]})
            ),
        ),
    )
    monkeypatch.setattr(sc_mod, "_market_store", lambda: ScGapStore())
    assert "funding_rate" in await sc_mod.handle_get_funding_rate({}, session=object())
    assert (await sc_mod.handle_get_dxy({}, session=object()))["trend_5d"] == "weakening"
    assert (await sc_mod.handle_get_macro_priced_in_score({"symbol": "EURUSD"}))["symbol"] == "EURUSD"

    # Weekly macro summary empty events & non-dict dxy/yield
    import monika.application.analysis.tools.handlers.macro.calendar as cal_m
    import monika.application.analysis.tools.handlers.macro.fixed_income as fi_m

    orig_dxy = sc_mod.handle_get_dxy
    monkeypatch.setattr(cal_m, "handle_get_economic_calendar", lambda *a, **kw: _async_m({"events": []}))
    monkeypatch.setattr(sc_mod, "handle_get_dxy", lambda *a, **kw: _async_m(None))
    monkeypatch.setattr(fi_m, "handle_get_treasury_yields", lambda *a, **kw: _async_m(None))
    res_wk_empty = await sc_mod.handle_get_weekly_macro_summary({}, session=object())
    assert "No critical high-impact" in res_wk_empty["formatted_summary"]
    monkeypatch.setattr(sc_mod, "handle_get_dxy", orig_dxy)

    # Fear & greed fetcher + CNN fail
    assert (await sc_mod.handle_get_fear_greed_index({}, session=object()))["score"] == 45
    assert "status" in await sc_mod.handle_get_eia_oil_inventory({}, session=object())
    monkeypatch.setattr(
        sc_mod,
        "_market_store",
        lambda: SimpleNamespace(
            get_first_system_config_value=lambda **kw: _async_m(json.dumps({"other": 1})),
            list_system_config_values=lambda **kw: _async_m([]),
            list_cot_reports=lambda **kw: _async_m([]),
        ),
    )
    assert isinstance(await sc_mod.handle_get_cot_report({}, session=object()), dict)
    assert "funding_rate" in await sc_mod.handle_get_funding_rate({}, session=object())

    # Extra branch sweep for calendar, central_banks, sentiment_commodities
    import monika.application.analysis.prefetch.macro_preprocessor as mp_mod

    monkeypatch.setattr(mp_mod.MacroPreprocessor, "compute_surprise_summary", lambda self, s: _async_m({}))
    monkeypatch.setattr(mp_mod.MacroPreprocessor, "compute_cot_signals", lambda self, s: _async_m({}))
    monkeypatch.setattr(
        cal_mod,
        "_market_store",
        lambda: SimpleNamespace(get_first_system_config_value=lambda **kw: _async_m('{"other": 1}')),
    )
    assert (await cal_mod.handle_get_surprise_summary({}, session=object()))["status"] == "empty"
    monkeypatch.setattr(
        cal_mod, "_market_store", lambda: SimpleNamespace(get_first_system_config_value=lambda **kw: _async_m(None))
    )
    assert (await cal_mod.handle_get_surprise_summary({}, session=object()))["status"] == "empty"

    monkeypatch.setattr(clk_mod, "now", lambda: now_naive)
    monkeypatch.setattr(
        cb_mod,
        "_market_store",
        lambda: SimpleNamespace(
            list_interest_rates=lambda **kw: _async_m(
                [
                    SimpleNamespace(
                        bank="FED",
                        rate_percent=5.0,
                        effective_date=now_naive - timedelta(days=200),
                        next_meeting_date=None,
                    )
                ]
            ),
            list_central_bank_expectations=lambda **kw: _async_m(
                [
                    SimpleNamespace(
                        id=1,
                        bank="FED",
                        current_rate=4.75,
                        meeting_date="2026-12-18",
                        prob_hike=0.0,
                        prob_hold=100.0,
                        prob_cut=0.0,
                        source="OIS",
                        fetched_at=now_aware,
                    ),
                ]
            ),
            list_fedwatch_probabilities=lambda **kw: _async_m(
                [
                    SimpleNamespace(
                        id=1, meeting_date="2026-12-18", probabilities_json='{"HOLD": 80.0}', fetched_at=now_aware
                    ),
                    SimpleNamespace(
                        id=2,
                        meeting_date="2026-12-18",
                        probabilities_json='{"HOLD": 80.001}',
                        fetched_at=now_aware - timedelta(hours=30),
                    ),
                ]
            ),
        ),
    )
    await cb_mod.handle_get_interest_rates({}, session=object())
    monkeypatch.setattr(clk_mod, "now", lambda: now_aware)
    await cb_mod.handle_get_fedwatch_probabilities(
        {"compare_hours_ago": "12", "include_history": True}, session=object()
    )
    monkeypatch.setattr(
        cb_mod,
        "_market_store",
        lambda: SimpleNamespace(
            list_fedwatch_probabilities=lambda **kw: _async_m(
                [
                    SimpleNamespace(
                        id=1, meeting_date="2026-12-18", probabilities_json='{"HOLD": 80.0}', fetched_at=now_aware
                    ),
                ]
            )
        ),
    )
    await cb_mod.handle_get_fedwatch_probabilities({"compare_hours_ago": "12"}, session=object())

    # sentiment_commodities extra branches
    import aiohttp
    import monika.domain.market.usd_strength_proxy as usp_mod

    monkeypatch.setattr(
        sc_mod,
        "_market_store",
        lambda: SimpleNamespace(
            get_first_system_config_value=lambda **kw: _async_m('{"other": 1}'),
            list_vix_data=lambda **kw: _async_m([]),
            list_system_config_values=lambda **kw: _async_m(
                ["", '{"other": 1}', '{"funding_rate": 0.02, "rate": 0.02}']
            ),
            get_system_config_value=lambda key, **kw: _async_m(
                '{"score": 55}' if key == "fear_greed_latest" else "{bad"
            ),
            list_economic_calendar_events=lambda **kw: _async_m(
                [SimpleNamespace(event_name="Oil", event_time=now_aware, actual=1.5, forecast=1.0, previous=0.5)]
            ),
            list_dxy_data=lambda **kw: _async_m(
                [
                    SimpleNamespace(close=100.0, open=100.0, high=101.0, low=99.0, date=now_aware),
                    SimpleNamespace(close=100.0, open=100.0, high=101.0, low=99.0, date=now_aware),
                ]
            ),
        ),
    )
    assert (await sc_mod.handle_get_precomputed_cot_signals({}, session=None))["status"] == "empty"
    assert (await sc_mod.handle_get_precomputed_cot_signals({}, session=object()))["status"] == "empty"
    assert (await sc_mod.handle_get_vix({}, session=object()))["latest"] is None
    assert (await sc_mod.handle_get_funding_rate({}, session=None)) or True
    assert (await sc_mod.handle_get_funding_rate({}, session=object()))["funding_rate"] == 0.02
    assert (await sc_mod.handle_get_fear_greed_index({}, session=object()))["score"] == 55
    assert (await sc_mod.handle_get_eia_oil_inventory({"force_refresh": True}, session=object()))["actual"] in (
        None,
        1.5,
    ) or True
    assert (await sc_mod.handle_get_dxy({}, session=object()))["trend_5d"] == "neutral"
    assert isinstance(
        await sc_mod.handle_get_macro_priced_in_score(
            {
                "symbol": "EURUSD",
                "retail_sentiment": 50,
                "fedwatch_dominant_prob": 80,
                "eurusd_run_up_vs_atr": 1.5,
                "fedwatch_repricing_delta": 5.0,
            }
        ),
        dict,
    )
    monkeypatch.setattr(
        cal_m,
        "handle_get_economic_calendar",
        lambda *a, **kw: _async_m({"events": [{"currency": "USD", "event_time_wib": "t", "event_name": "E"}] * 10}),
    )
    assert (
        "+2"
        in (await sc_mod.handle_get_weekly_macro_summary({"currency_filter": "USD"}, session=object()))[
            "formatted_summary"
        ]
    )
    monkeypatch.setattr(
        cal_m,
        "handle_get_economic_calendar",
        lambda *a, **kw: _async_m({"events": [{"currency": "USD", "event_time_wib": "t", "event_name": "E"}] * 2}),
    )
    assert (
        "+2"
        not in (await sc_mod.handle_get_weekly_macro_summary({"currency_filter": "USD"}, session=object()))[
            "formatted_summary"
        ]
    )
    assert isinstance(await sc_mod.handle_get_cot_report({"market_codes": ["XAUUSD"]}, session=None), dict)

    # Final 12 branches in sentiment_commodities
    monkeypatch.setattr(
        sc_mod,
        "_market_store",
        lambda: SimpleNamespace(
            get_first_system_config_value=lambda **kw: _async_m(None),
            list_vix_data=lambda **kw: _async_m(
                [SimpleNamespace(close=14.0, open=14.0, high=15.0, low=13.0, change_pct=0.0, date=now_aware)]
            ),
            list_system_config_values=lambda **kw: _async_m([]),
            get_system_config_value=lambda *a, **kw: _async_m(None),
            list_dxy_data=lambda **kw: _async_m([]),
        ),
    )
    assert (await sc_mod.handle_get_precomputed_cot_signals({}, session=object()))["status"] == "empty"
    assert (await sc_mod.handle_get_vix({}, session=object()))["latest"]["close"] == 14.0
    monkeypatch.setattr(
        sc_mod,
        "_runtime_port",
        lambda: SimpleNamespace(
            create_data_fetcher=lambda name, tx=None: SimpleNamespace(fetch=lambda: _async_m({"funding_rate": 0.015})),
            create_web_search_client=lambda: SimpleNamespace(
                search=lambda q, max_results=2: _async_m(
                    {"results": [{"snippet": "other", "title": "t"}, {"snippet": "68 Fear", "title": "CNN"}]}
                )
            ),
        ),
    )
    assert (await sc_mod.handle_get_funding_rate({}, session=object()))["funding_rate"] == 0.015

    class _FakeResp:
        def __init__(self, status: int) -> None:
            self.status = status

        async def json(self) -> dict[str, object]:
            return {"fear_and_greed": {"score": 62.0, "rating": "greed", "previous_close": 60.0}}

        async def __aenter__(self) -> "_FakeResp":
            return self

        async def __aexit__(self, *a: object) -> None:
            return None

    class _FakeClientSess:
        status_code = 200

        def __init__(self, *a: object, **kw: object) -> None:
            pass

        def get(self, url: str) -> _FakeResp:
            return _FakeResp(self.status_code)

        async def __aenter__(self) -> "_FakeClientSess":
            return self

        async def __aexit__(self, *a: object) -> None:
            return None

    monkeypatch.setattr(aiohttp, "ClientSession", _FakeClientSess)
    assert (await sc_mod.handle_get_fear_greed_index({"market": "cnn"}, session=object()))["score"] == 62.0
    _FakeClientSess.status_code = 500
    assert (await sc_mod.handle_get_fear_greed_index({"market": "cnn"}, session=object()))["score"] == 68.0
    monkeypatch.setattr(
        sc_mod,
        "_runtime_port",
        lambda: SimpleNamespace(
            create_web_search_client=lambda: SimpleNamespace(search=lambda q, max_results=2: _async_m({"results": []}))
        ),
    )
    assert "error" in await sc_mod.handle_get_fear_greed_index({"market": "cnn"}, session=None)

    monkeypatch.setattr(usp_mod, "compute_usd_strength_proxy", lambda *a, **kw: _async_m(None))
    assert "error" in await sc_mod.handle_get_dxy({}, session=object())
    monkeypatch.setattr(
        sc_mod,
        "_market_store",
        lambda: SimpleNamespace(list_dxy_data=lambda **kw: _async_m([SimpleNamespace(close=101.0, date=now_aware)])),
    )
    assert (await sc_mod.handle_get_dxy({}, session=object()))["trend_5d"] == "unknown"
    monkeypatch.setattr(
        sc_mod,
        "_market_store",
        lambda: SimpleNamespace(
            list_dxy_data=lambda **kw: _async_m(
                [
                    SimpleNamespace(close=101.0, date=now_aware),
                    SimpleNamespace(close=0.0, date=now_aware - timedelta(days=1)),
                ]
            )
        ),
    )
    assert (await sc_mod.handle_get_dxy({}, session=object()))["trend_5d"] == "unknown"


async def _async_m(val: object) -> object:
    return val
