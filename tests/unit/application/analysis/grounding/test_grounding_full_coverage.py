"""Honest full-coverage tests for analysis/grounding (MarketGroundingEngine & ProvenanceLedger)."""

from __future__ import annotations

from datetime import datetime, timezone
from types import SimpleNamespace
from typing import Any, Optional

import pandas as pd
import pytest

from monika.application.analysis.grounding import MarketGroundingEngine, ProvenanceLedger
from monika.application.analysis.grounding.provenance_tagger import AutomatedFigureRedactionGate
from monika.domain.ports import analysis_repository as analysis_repo_port


class _FakeBarRepo:
    def __init__(self, d1_bars=None, h4_bars=None, raise_exc: bool = False):
        self._d1 = d1_bars or []
        self._h4 = h4_bars or []
        self._raise = raise_exc

    async def get_recent_bars(self, sym: str, timeframe: str, limit: int, as_of=None):
        if self._raise:
            raise RuntimeError("repo unavailable")
        return self._d1 if timeframe == "D1" else self._h4


class _FakeAnalysisDataPort:
    def __init__(
        self,
        *,
        d1_raw=None,
        h4_raw=None,
        m15_raw=None,
        m15_win=None,
        raise_main: bool = False,
        raise_m15: bool = False,
    ):
        self._d1 = d1_raw or []
        self._h4 = h4_raw or []
        self._m15 = m15_raw or []
        self._m15_win = m15_win or []
        self._raise_main = raise_main
        self._raise_m15 = raise_m15

    async def get_ohlcv_bars(self, sym: str, timeframe: str, limit: int, as_of=None):
        if timeframe == "M15":
            if self._raise_m15:
                raise RuntimeError("m15 error")
            return self._m15
        if self._raise_main:
            raise RuntimeError("port error")
        return self._d1 if timeframe == "D1" else self._h4

    async def get_ohlcv_bars_window(self, sym: str, timeframe: str, start_time, end_time, limit: int = 200):
        return self._m15_win


@pytest.mark.asyncio
async def test_market_grounding_engine_all_branches(monkeypatch: pytest.MonkeyPatch) -> None:
    # Empty symbol & session, reversed signature with non-str non-empty/empty session
    assert await MarketGroundingEngine.build_grounding_table("", None) == ""
    assert await MarketGroundingEngine.build_grounding_table(object(), None) == ""

    # List / tuple signature both positions
    naive_ts = datetime(2026, 2, 1, 10, 0)
    h4_rows = [
        SimpleNamespace(timestamp=naive_ts, open=1.08, high=1.09, low=1.07, close=1.085, volume=100.0),
        SimpleNamespace(timestamp=naive_ts, open=1.085, high=1.095, low=1.08, close=1.09, volume=150.0),
    ]
    repo_h4 = _FakeBarRepo(d1_bars=[], h4_bars=h4_rows)
    res_list = await MarketGroundingEngine.build_grounding_table(["EURUSD", ""], None, repository=repo_h4)
    assert "EURUSD" in res_list

    res_rev_list = await MarketGroundingEngine.build_grounding_table(object(), ["EURUSD", ""], repository=repo_h4)
    assert "EURUSD" in res_rev_list

    res_rev_str = await MarketGroundingEngine.build_grounding_table(object(), "EURUSD", repository=repo_h4)
    assert "EURUSD" in res_rev_str

    # Repo exception fallback
    assert (
        await MarketGroundingEngine.build_grounding_table("EURUSD", None, repository=_FakeBarRepo(raise_exc=True)) == ""
    )

    # Empty repo and empty session -> empty
    assert await MarketGroundingEngine.build_grounding_table("EURUSD", None, repository=None) == ""

    # Port returning None -> empty (patch exact local binding)
    monkeypatch.setattr(
        "monika.application.analysis.grounding.market_grounding.get_analysis_data_port",
        lambda sess: None,
    )
    assert await MarketGroundingEngine.build_grounding_table("EURUSD", object()) == ""
    assert "EURUSD" in await MarketGroundingEngine.build_grounding_table("EURUSD", object(), repository=repo_h4)

    # Port throwing exception -> empty
    err_port = _FakeAnalysisDataPort(raise_main=True)
    monkeypatch.setattr(
        "monika.application.analysis.grounding.market_grounding.get_analysis_data_port",
        lambda sess: err_port,
    )
    assert await MarketGroundingEngine.build_grounding_table("EURUSD", object()) == ""

    # Port with D1 empty -> H4 fallback + M15 intraday adjustment + naive timestamp without tz
    d1_raw = []
    h4_raw = [{"timestamp": naive_ts, "open": 1.1, "high": 1.11, "low": 1.09, "close": 1.105, "volume": 50}]
    m15_raw = [{"timestamp": naive_ts, "open": 1.104, "high": 1.108, "low": 1.103, "close": 1.107, "volume": 10}]
    m15_win = [{"high": 1.120, "low": 1.080}]
    port_ok = _FakeAnalysisDataPort(d1_raw=d1_raw, h4_raw=h4_raw, m15_raw=m15_raw, m15_win=m15_win)
    monkeypatch.setattr(
        "monika.application.analysis.grounding.market_grounding.get_analysis_data_port",
        lambda sess: port_ok,
    )
    tbl_m15 = await MarketGroundingEngine.build_grounding_table("EURUSD", object())
    assert "1.1200" in tbl_m15 and "1.0800" in tbl_m15

    # M15 raising exception is caught cleanly + empty today_m15
    port_m15_err = _FakeAnalysisDataPort(d1_raw=h4_raw, raise_m15=True)
    monkeypatch.setattr(
        "monika.application.analysis.grounding.market_grounding.get_analysis_data_port",
        lambda sess: port_m15_err,
    )
    assert "EURUSD" in await MarketGroundingEngine.build_grounding_table("EURUSD", object(), as_of=naive_ts)

    port_no_today = _FakeAnalysisDataPort(d1_raw=h4_raw, m15_raw=m15_raw, m15_win=[])
    monkeypatch.setattr(
        "monika.application.analysis.grounding.market_grounding.get_analysis_data_port",
        lambda sess: port_no_today,
    )
    assert "EURUSD" in await MarketGroundingEngine.build_grounding_table("EURUSD", object())

    # Naive timestamp AND tz-aware timestamp paths
    naive_row_repo = _FakeBarRepo(
        d1_bars=[SimpleNamespace(timestamp=naive_ts, open=1.0, high=1.1, low=0.9, close=1.05, volume=1.0)]
    )
    assert "2026-02-01" in await MarketGroundingEngine.build_grounding_table("EURUSD", None, repository=naive_row_repo)
    tz_ts = datetime(2026, 2, 1, 10, 0, tzinfo=timezone.utc)
    assert "2026-02-01" in await MarketGroundingEngine.build_grounding_table(
        "EURUSD", None, repository=naive_row_repo, as_of=tz_ts
    )

    # Row without timestamp falls back cleanly to datetime.now()
    no_ts_repo = _FakeBarRepo(d1_bars=[SimpleNamespace(open=1.0, high=1.1, low=0.9, close=1.05, volume=1.0)])
    assert "Generated at:" in await MarketGroundingEngine.build_grounding_table("EURUSD", None, repository=no_ts_repo)

    # format_grounding_from_df paths
    assert MarketGroundingEngine.format_grounding_from_df("EURUSD", None) == ""
    df_naive_dt = pd.DataFrame(
        {"open": [1.0, 1.05], "high": [1.1, 1.15], "low": [0.95, 1.0], "close": [1.05, 1.12], "volume": [10, 20]},
        index=[datetime(2026, 2, 1, 10, 0), datetime(2026, 2, 1, 11, 0)],
    )
    assert "EURUSD" in MarketGroundingEngine.format_grounding_from_df("EURUSD", df_naive_dt)

    # Non-datetime index object: returning datetime vs non-datetime vs raising in to_pydatetime()
    class _GoodIdxObj:
        def to_pydatetime(self):
            return datetime(2026, 2, 1, 12, 0, tzinfo=timezone.utc)

        def __str__(self) -> str:
            return "2026-02-01"

    class _NonDtIdxObj:
        def to_pydatetime(self):
            return "not-a-datetime"

        def __str__(self) -> str:
            return "2026-02-01"

    df_good_idx = pd.DataFrame(
        {"open": [1.0], "high": [1.1], "low": [0.9], "close": [1.05], "volume": [10]},
        index=[_GoodIdxObj()],
    )
    assert "2026-02-01 12:00:00 UTC" in MarketGroundingEngine.format_grounding_from_df("EURUSD", df_good_idx)

    df_non_dt_idx = pd.DataFrame(
        {"open": [1.0], "high": [1.1], "low": [0.9], "close": [1.05], "volume": [10]},
        index=[_NonDtIdxObj()],
    )
    assert "Generated at:" in MarketGroundingEngine.format_grounding_from_df("EURUSD", df_non_dt_idx)

    # Check _BadIdxObj too (was preserved? restore below)
    class _BadIdxObj:
        def to_pydatetime(self):
            raise RuntimeError("boom")

        def __str__(self) -> str:
            return "2026-02-01"

    df_bad_idx = pd.DataFrame(
        {"open": [1.0], "high": [1.1], "low": [0.9], "close": [1.05], "volume": [10]},
        index=[_BadIdxObj()],
    )
    assert "EURUSD" in MarketGroundingEngine.format_grounding_from_df("EURUSD", df_bad_idx)
    assert "UTC" in MarketGroundingEngine.format_grounding_from_df("EURUSD", df_bad_idx, as_of=naive_ts)


def test_provenance_tagger_and_redaction_gate_full_coverage() -> None:
    ledger = ProvenanceLedger()
    assert ledger.register_from_tool_output("t", {"nested": [1.085, True, "skip"], "b": {"x": 2000}}) == 2
    assert len(ledger.facts) == 2

    assert ledger.verify_text_citations("") == (0, 0, [])
    # Structural ints (1, 14, 100) are skipped
    assert ledger.verify_text_citations("periods 1, 14, 100 and observed 1.085") == (1, 0, [])

    assert ledger.redact_unprovenanced_figures("") == ("", [])
    sanitized, redacted = ledger.redact_unprovenanced_figures(
        "count 3 at 1.085 vs hallucinated 9.999",
        allowed_common_ints=[3.0],
    )
    assert "1.085" in sanitized and 9.999 in redacted

    # verify_lot_size edge & fallback instrument paths (unknown custom prefixes bypass INSTRUMENT_SPECS)
    assert not ledger.verify_lot_size("EURUSD", 0.0)[0]
    assert not ledger.verify_lot_size("EURUSD", 0.005)[0]
    assert not ledger.verify_lot_size("EURUSD", 150.0)[0]
    assert ledger.verify_lot_size("EURUSD", 0.5, account_equity=None)[0]
    assert ledger.verify_lot_size("CUSTOM_XAU", 0.1, account_equity=10000.0, entry_price=2000.0)[0]
    assert ledger.verify_lot_size("CUSTOM_BTC", 0.1, account_equity=10000.0, entry_price=50000.0)[0]
    assert ledger.verify_lot_size("CUSTOM_ETH", 0.1, account_equity=10000.0, entry_price=2500.0)[0]
    assert ledger.verify_lot_size("CUSTOM_OIL", 0.1, account_equity=10000.0, entry_price=75.0)[0]
    # USD base with entry + sl exceeding 2.5x theoretical lot
    ok_lot, err_lot = ledger.verify_lot_size(
        "USDCHF",
        lot_size=1.0,
        account_equity=5000.0,
        entry_price=0.9000,
        stop_loss=0.8800,
        risk_pct=1.0,
        max_leverage=30.0,
    )
    assert not ok_lot and err_lot is not None

    # verify_spread paths
    assert not ledger.verify_spread("EURUSD", empirical_spread=-1.0)[0]
    assert not ledger.verify_spread("EURUSD", empirical_spread=80.0, max_spread_ceiling=60.0)[0]
    assert not ledger.verify_spread("EURUSD", empirical_spread=10.0, cited_spread=25.0)[0]
    assert ledger.verify_spread("EURUSD", empirical_spread=10.0, cited_spread=11.0)[0]
    assert ledger.verify_spread("EURUSD", empirical_spread=None, cited_spread=11.0)[0]

    # zero SL distance branch + safe lot below 2.5x threshold + non-USD fallback margin
    assert ledger.verify_lot_size("EURUSD", 0.05, account_equity=10000.0, entry_price=1.10, stop_loss=1.10)[0]
    assert ledger.verify_lot_size("EURUSD", 0.05, account_equity=10000.0, entry_price=1.10, stop_loss=1.095)[0]

    # verify_margin paths (including fallback contract size branch when get_instrument_spec raises)
    assert not ledger.verify_margin("EURUSD", 0.1, 1.1, free_margin=0.0)[0]
    assert ledger.verify_margin("USDCHF", 0.01, 0.9, free_margin=5000.0, leverage=100.0)[0]
    assert ledger.verify_margin("EURJPY", 0.01, 160.0, free_margin=5000.0, leverage=100.0)[0]
    assert ledger.verify_margin("EURUSD", 0.01, 1.1, free_margin=5000.0, leverage=100.0)[0]

    # Trigger fallback contract sizes in verify_margin when get_instrument_spec errors
    def _boom_spec(sym: str):
        raise RuntimeError("spec store down")

    with pytest.MonkeyPatch.context() as mp:
        mp.setattr("monika.domain.risk.position_sizing.get_instrument_spec", _boom_spec)
        assert not ledger.verify_margin("CUSTOM_XAU", 5.0, 2000.0, free_margin=500.0, leverage=100.0)[0]
        assert ledger.verify_margin("CUSTOM_BTC", 0.01, 50000.0, free_margin=5000.0, leverage=100.0)[0]
        assert ledger.verify_margin("CUSTOM_ETH", 0.1, 2000.0, free_margin=5000.0, leverage=100.0)[0]
        assert ledger.verify_margin("CUSTOM_OIL", 0.01, 70.0, free_margin=5000.0, leverage=100.0)[0]
        assert ledger.verify_margin("CUSTOM_FX", 0.01, 1.1, free_margin=5000.0, leverage=100.0)[0]

    # Trigger risk_per_lot_usd == 0.0 safety exit with zero-contract spec
    with pytest.MonkeyPatch.context() as mp:
        mp.setattr(
            "monika.domain.risk.position_sizing.get_instrument_spec", lambda s: SimpleNamespace(contract_size=0.0)
        )
        assert ledger.verify_lot_size("EURUSD", 0.05, account_equity=10000.0, entry_price=1.10, stop_loss=1.095)[0]

    # verify_equity + verify_trade_parameters both pass and fail paths
    assert not ledger.verify_equity(None)[0]
    assert not ledger.verify_equity(10.0, min_equity=50.0)[0]

    ok_tp, errs_tp, meta_tp = ledger.verify_trade_parameters(
        proposal={"symbol": "EURUSD", "entry_price": 1.10, "stop_loss": 1.09, "lot_size": 0.05, "spread": 1.5},
        market_snapshot={"account_equity": 10000.0, "free_margin": 9000.0, "spread": 1.5},
    )
    assert ok_tp and meta_tp["verified_extended"] == 4

    ok_bad, errs_bad, meta_bad = ledger.verify_trade_parameters(
        proposal={"symbol": "EURUSD", "entry_price": 1.10, "stop_loss": 1.09, "lot_size": 10.0, "spread": 30.0},
        market_snapshot={"account_equity": 20.0, "free_margin": 10.0, "spread": 2.0},
    )
    assert not ok_bad and len(errs_bad) >= 3 and meta_bad["verified_extended"] == 0

    ok_empty, errs_empty, _ = ledger.verify_trade_parameters(proposal={}, market_snapshot={"symbol": "EURUSD"})
    assert ok_empty and errs_empty == []

    # AutomatedFigureRedactionGate
    gate = AutomatedFigureRedactionGate(ledger=ledger, strict=True)
    clean_pl, redacted_nums, passed = gate.sanitize_payload(
        {"rationale": "Hold at 777.88", "reason": "", "other": 123},
        text_fields=["rationale", "reason"],
    )
    assert not passed and 777.88 in redacted_nums and not clean_pl["_redaction_gate"]["passed"]

    ok_pl, ok_red, ok_passed = gate.sanitize_payload({"rationale": "Verified at 1.085"})
    assert ok_passed and ok_red == []
