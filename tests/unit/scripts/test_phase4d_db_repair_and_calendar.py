"""Phase 4D unit tests for DB repair and economic calendar update scripts."""

from __future__ import annotations

from contextlib import asynccontextmanager
from datetime import datetime, timezone
import importlib
from pathlib import Path
import runpy
import sys
from types import SimpleNamespace

import pandas as pd
import pytest

REPO_ROOT = Path(__file__).resolve().parents[3]
SCRIPTS_DIR = REPO_ROOT / "scripts"


def _load_script(monkeypatch, name: str):
    src_dir = str(REPO_ROOT / "src")
    if src_dir not in sys.path:
        monkeypatch.setattr(sys, "path", [src_dir, *sys.path])
    if str(SCRIPTS_DIR) not in sys.path:
        monkeypatch.setattr(sys, "path", [str(SCRIPTS_DIR), *sys.path])
    mod = importlib.import_module(name)
    return importlib.reload(mod)


class _Result:
    def __init__(self, *, scalar_val=None, rows=None, rowcount=0):
        self._scalar = scalar_val
        self._rows = list(rows or [])
        self.rowcount = rowcount

    def scalar(self):
        return self._scalar

    def scalar_one(self):
        return self._scalar

    def scalar_one_or_none(self):
        return self._scalar

    def all(self):
        return self._rows


# ---------------------------------------------------------------------------
# 1. scripts/cleanup_fvg_duplicates.py
# ---------------------------------------------------------------------------


@pytest.mark.asyncio
async def test_cleanup_fvg_duplicates_all_branches(monkeypatch) -> None:
    src_dir = str(REPO_ROOT / "src")
    monkeypatch.setattr(sys, "path", [p for p in sys.path if p != src_dir])
    mod = _load_script(monkeypatch, "cleanup_fvg_duplicates")

    class _FakeSess:
        def __init__(self, results):
            self._iter = iter(results)
            self.committed = False

        async def execute(self, stmt):
            return next(self._iter)

        async def commit(self):
            self.committed = True

    # No duplicates
    @asynccontextmanager
    async def _sess_clean():
        yield _FakeSess([_Result(scalar_val=5), _Result(scalar_val=5)])

    monkeypatch.setattr(mod, "get_session", _sess_clean)
    assert await mod.deduplicate_fvgs(dry_run=True) == 0

    # Duplicates in dry_run
    @asynccontextmanager
    async def _sess_dry():
        yield _FakeSess([_Result(scalar_val=8), _Result(scalar_val=5)])

    monkeypatch.setattr(mod, "get_session", _sess_dry)
    assert await mod.deduplicate_fvgs(dry_run=True) == 3

    # Duplicates in execute mode
    s_exec = _FakeSess([_Result(scalar_val=8), _Result(scalar_val=5), _Result(rowcount=3), _Result(scalar_val=5)])

    @asynccontextmanager
    async def _sess_exec():
        yield s_exec

    monkeypatch.setattr(mod, "get_session", _sess_exec)
    assert await mod.deduplicate_fvgs(dry_run=False) == 3
    assert s_exec.committed


def test_cleanup_fvg_duplicates_main_and_guard(monkeypatch) -> None:
    mod = _load_script(monkeypatch, "cleanup_fvg_duplicates")

    async def _ret_ok(dry_run=True):
        return 0

    async def _ret_neg(dry_run=True):
        return -1

    monkeypatch.setattr(mod, "deduplicate_fvgs", _ret_ok)
    monkeypatch.setattr(sys, "argv", ["cleanup_fvg_duplicates.py", "--dry-run"])
    with pytest.raises(SystemExit) as exc0:
        mod.main()
    assert exc0.value.code == 0

    monkeypatch.setattr(mod, "deduplicate_fvgs", _ret_neg)
    monkeypatch.setattr(sys, "argv", ["cleanup_fvg_duplicates.py", "--execute"])
    with pytest.raises(SystemExit) as exc1:
        mod.main()
    assert exc1.value.code == 1

    # __main__ guard
    import monika.infrastructure.database.db as db_mod

    class _MinSess:
        async def execute(self, stmt):
            return _Result(scalar_val=0)

    @asynccontextmanager
    async def _min_get_session():
        yield _MinSess()

    monkeypatch.setattr(db_mod, "get_session", _min_get_session)
    src_dir = str(REPO_ROOT / "src")
    monkeypatch.setattr(sys, "path", [p for p in sys.path if p != src_dir])
    monkeypatch.setattr(sys, "argv", ["cleanup_fvg_duplicates.py"])
    with pytest.raises(SystemExit) as exc2:
        runpy.run_path(str(SCRIPTS_DIR / "cleanup_fvg_duplicates.py"), run_name="__main__")
    assert exc2.value.code == 0


# ---------------------------------------------------------------------------
# 2. scripts/repair_price_ohlcv.py
# ---------------------------------------------------------------------------


@pytest.mark.asyncio
async def test_repair_price_ohlcv_core_functions(monkeypatch, capsys) -> None:
    src_dir = str(REPO_ROOT / "src")
    monkeypatch.setattr(sys, "path", [p for p in sys.path if p != src_dir])
    mod = _load_script(monkeypatch, "repair_price_ohlcv")

    class _Sess:
        def __init__(self, results):
            self._iter = iter(results)
            self.committed = 0

        async def execute(self, stmt, params=None):
            return next(self._iter)

        async def commit(self):
            self.committed += 1

    # ensure_schema_ready: both missing -> creates col & table
    s_missing = _Sess(
        [
            _Result(scalar_val=None),
            _Result(),
            _Result(),
            _Result(scalar_val=None),
            _Result(),
        ]
    )
    await mod.ensure_schema_ready(s_missing)
    assert s_missing.committed == 2

    # ensure_schema_ready: both already exist
    s_exists = _Sess([_Result(scalar_val="canonical_timestamp"), _Result(scalar_val="price_ohlcv_rejected")])
    await mod.ensure_schema_ready(s_exists)
    assert s_exists.committed == 0

    # backfill_canonical_timestamps: empty & non-empty
    assert await mod.backfill_canonical_timestamps(_Sess([_Result(rows=[])]), 0) == 0
    ts = datetime(2026, 1, 5, 12, 0, tzinfo=timezone.utc)
    s_bf = _Sess([_Result(rows=[(1, ts, "H1")]), _Result()])
    assert await mod.backfill_canonical_timestamps(s_bf, 0) == 1
    assert s_bf.committed == 1

    # deduplicate_price_ohlcv: no dups, dups dry_run, dups execute
    monkeypatch.setattr(mod, "load_settings", lambda: {})
    monkeypatch.setattr(mod.BrokerTimeResolver, "resolve_offset_seconds", classmethod(lambda cls, s: 0))

    # Case A: 1 backfill batch then 0, 0 dups
    s_dedup0 = _Sess(
        [
            _Result(scalar_val="canonical_timestamp"),
            _Result(scalar_val="price_ohlcv_rejected"),
            _Result(rows=[(1, ts, "H1")]),
            _Result(),
            _Result(rows=[]),
            _Result(rows=[]),
        ]
    )

    @asynccontextmanager
    async def _gs_0():
        yield s_dedup0

    monkeypatch.setattr(mod, "get_session", _gs_0)
    assert await mod.deduplicate_price_ohlcv(dry_run=True) == 0

    # Case B: dups dry_run
    s_dedup_dry = _Sess(
        [
            _Result(scalar_val="canonical_timestamp"),
            _Result(scalar_val="price_ohlcv_rejected"),
            _Result(rows=[]),
            _Result(rows=[("EURUSD", "H1", ts, 3)]),
        ]
    )

    @asynccontextmanager
    async def _gs_dry():
        yield s_dedup_dry

    monkeypatch.setattr(mod, "get_session", _gs_dry)
    assert await mod.deduplicate_price_ohlcv(dry_run=True) == 2

    # Case C: dups execute
    s_dedup_exec = _Sess(
        [
            _Result(scalar_val="canonical_timestamp"),
            _Result(scalar_val="price_ohlcv_rejected"),
            _Result(rows=[]),
            _Result(rows=[("EURUSD", "H1", ts, 3)]),
            _Result(),
            _Result(rowcount=2),
        ]
    )

    @asynccontextmanager
    async def _gs_exec():
        yield s_dedup_exec

    monkeypatch.setattr(mod, "get_session", _gs_exec)
    assert await mod.deduplicate_price_ohlcv(dry_run=False) == 2

    # repair_w1_canonical_timestamps: 0 updates, >0 dry_run, >0 execute
    canon = mod.BrokerTimeResolver.to_canonical_bar_timestamp(ts, "W1", offset_seconds=0)
    s_w1_0 = _Sess([_Result(rows=[(1, "EURUSD", ts, canon)])])

    @asynccontextmanager
    async def _gs_w1_0():
        yield s_w1_0

    monkeypatch.setattr(mod, "get_session", _gs_w1_0)
    assert await mod.repair_w1_canonical_timestamps(dry_run=True) == 0

    bad_canon = datetime(2026, 1, 1, 0, 0, tzinfo=timezone.utc)
    s_w1_dry = _Sess([_Result(rows=[(1, "EURUSD", ts, bad_canon)])])

    @asynccontextmanager
    async def _gs_w1_dry():
        yield s_w1_dry

    monkeypatch.setattr(mod, "get_session", _gs_w1_dry)
    assert await mod.repair_w1_canonical_timestamps(dry_run=True) == 1

    s_w1_exec = _Sess([_Result(rows=[(1, "EURUSD", ts, bad_canon)]), _Result(), _Result()])

    @asynccontextmanager
    async def _gs_w1_exec():
        yield s_w1_exec

    monkeypatch.setattr(mod, "get_session", _gs_w1_exec)
    assert await mod.repair_w1_canonical_timestamps(dry_run=False) == 1

    # recompute_w1_indicators
    import monika.application.services.technical_indicator_service as tis_mod

    class _FakeTIS:
        def __init__(self, session):
            self.session = session

        async def compute_and_save(self, sym, tf):
            return 4

    s_ti = _Sess([])

    @asynccontextmanager
    async def _gs_ti():
        yield s_ti

    monkeypatch.setattr(tis_mod, "TechnicalIndicatorService", _FakeTIS)
    monkeypatch.setattr(mod, "get_session", _gs_ti)
    await mod.recompute_w1_indicators(["EURUSD"])
    assert s_ti.committed == 1

    # verify_duplicate_rate: clean (including total==0) vs duplicates detected
    s_ver_clean = _Sess([_Result(rows=[("EURUSD", "H1", 0, 0), ("XAUUSD", "H1", 10, 10)])])

    @asynccontextmanager
    async def _gs_vc():
        yield s_ver_clean

    monkeypatch.setattr(mod, "get_session", _gs_vc)
    assert await mod.verify_duplicate_rate() is True

    s_ver_dup = _Sess([_Result(rows=[("EURUSD", "H1", 10, 8)])])

    @asynccontextmanager
    async def _gs_vd():
        yield s_ver_dup

    monkeypatch.setattr(mod, "get_session", _gs_vd)
    assert await mod.verify_duplicate_rate() is False

    # fetch_clean_from_mt5: not connected & connected
    import monika.infrastructure.brokers.mt5.client as mt5_cli_mod

    class _FakeClientFail:
        def __init__(self, settings):
            pass

        async def ensure_connected(self):
            return False

    monkeypatch.setattr(mt5_cli_mod, "MT5Client", _FakeClientFail)
    await mod.fetch_clean_from_mt5(["EURUSD"])

    saved_calls = []

    class _FakeClientOk:
        def __init__(self, settings):
            pass

        async def ensure_connected(self):
            return True

        async def get_ohlcv(self, sym, tf, count):
            if tf == "H1":
                return pd.DataFrame([{"open": 1.0}])
            return pd.DataFrame()

        async def save_ohlcv(self, session, sym, tf, df):
            saved_calls.append((sym, tf, len(df)))
            return len(df)

    s_mt5 = _Sess([])

    @asynccontextmanager
    async def _gs_mt5():
        yield s_mt5

    monkeypatch.setattr(mt5_cli_mod, "MT5Client", _FakeClientOk)
    monkeypatch.setattr(mod, "get_session", _gs_mt5)
    await mod.fetch_clean_from_mt5(["EURUSD"])
    assert saved_calls == [("EURUSD", "H1", 1)]

    # quarantine_null_canonical_rows: 0 rows, >0 dry_run, >0 execute
    s_q0 = _Sess(
        [_Result(scalar_val="canonical_timestamp"), _Result(scalar_val="price_ohlcv_rejected"), _Result(scalar_val=0)]
    )

    @asynccontextmanager
    async def _gs_q0():
        yield s_q0

    monkeypatch.setattr(mod, "get_session", _gs_q0)
    assert await mod.quarantine_null_canonical_rows(dry_run=True) == 0

    s_qdry = _Sess(
        [_Result(scalar_val="canonical_timestamp"), _Result(scalar_val="price_ohlcv_rejected"), _Result(scalar_val=5)]
    )

    @asynccontextmanager
    async def _gs_qdry():
        yield s_qdry

    monkeypatch.setattr(mod, "get_session", _gs_qdry)
    assert await mod.quarantine_null_canonical_rows(dry_run=True) == 5

    s_qexec = _Sess(
        [
            _Result(scalar_val="canonical_timestamp"),
            _Result(scalar_val="price_ohlcv_rejected"),
            _Result(scalar_val=5),
            _Result(),
            _Result(rowcount=5),
        ]
    )

    @asynccontextmanager
    async def _gs_qexec():
        yield s_qexec

    monkeypatch.setattr(mod, "get_session", _gs_qexec)
    assert await mod.quarantine_null_canonical_rows(dry_run=False) == 5
    assert s_qexec.committed == 1


@pytest.mark.asyncio
async def test_repair_price_ohlcv_main_and_guard(monkeypatch) -> None:
    mod = _load_script(monkeypatch, "repair_price_ohlcv")

    async def _noop(*a, **kw):
        return 0

    async def _clean():
        return True

    async def _dirty():
        return False

    # Default dry-run + dedup + clean verify
    monkeypatch.setattr(mod, "deduplicate_price_ohlcv", _noop)
    monkeypatch.setattr(mod, "verify_duplicate_rate", _clean)
    monkeypatch.setattr(sys, "argv", ["repair_price_ohlcv.py"])
    await mod.main()

    # --execute --fetch-mt5 + dirty verify
    called = []

    async def _fetch(syms):
        called.append("fetch")

    monkeypatch.setattr(mod, "fetch_clean_from_mt5", _fetch)
    monkeypatch.setattr(mod, "verify_duplicate_rate", _dirty)
    monkeypatch.setattr(sys, "argv", ["repair_price_ohlcv.py", "--execute", "--fetch-mt5"])
    await mod.main()
    assert "fetch" in called

    # --execute --repair-w1-canonical --recompute-w1-indicators
    monkeypatch.setattr(mod, "repair_w1_canonical_timestamps", _noop)
    monkeypatch.setattr(mod, "recompute_w1_indicators", lambda syms: _noop())
    monkeypatch.setattr(
        sys, "argv", ["repair_price_ohlcv.py", "--execute", "--repair-w1-canonical", "--recompute-w1-indicators"]
    )
    await mod.main()

    # --dry-run --repair-w1-canonical (skips recompute)
    monkeypatch.setattr(sys, "argv", ["repair_price_ohlcv.py", "--dry-run", "--repair-w1-canonical"])
    await mod.main()

    # --execute --quarantine-shifted-nulls
    quarantined = []

    async def _quarantine(dry_run=True):
        quarantined.append(dry_run)
        return 3

    monkeypatch.setattr(mod, "quarantine_null_canonical_rows", _quarantine)
    monkeypatch.setattr(sys, "argv", ["repair_price_ohlcv.py", "--execute", "--quarantine-shifted-nulls"])
    await mod.main()
    assert quarantined == [False]

    # Exception -> SystemExit(1)
    async def _boom(*a, **kw):
        raise RuntimeError("boom")

    monkeypatch.setattr(mod, "deduplicate_price_ohlcv", _boom)
    monkeypatch.setattr(sys, "argv", ["repair_price_ohlcv.py"])
    with pytest.raises(SystemExit) as exc:
        await mod.main()
    assert exc.value.code == 1


def test_repair_price_ohlcv_runpy_guard(monkeypatch, capsys) -> None:
    import monika.core.config.settings as settings_mod
    import monika.infrastructure.database.db as db_mod

    monkeypatch.setattr(settings_mod, "load_settings", lambda: {"trading": {"mt5": {"broker_utc_offset_hours": 3}}})

    class _MinSess:
        async def execute(self, stmt, params=None):
            return _Result(scalar_val="ok", rows=[])

    @asynccontextmanager
    async def _min_gs():
        yield _MinSess()

    monkeypatch.setattr(db_mod, "get_session", _min_gs)
    src_dir = str(REPO_ROOT / "src")
    monkeypatch.setattr(sys, "path", [p for p in sys.path if p != src_dir])
    monkeypatch.setattr(sys, "argv", ["repair_price_ohlcv.py", "--dry-run"])
    runpy.run_path(str(SCRIPTS_DIR / "repair_price_ohlcv.py"), run_name="__main__")
    assert "SYMBOL" in capsys.readouterr().out


# ---------------------------------------------------------------------------
# 3. scripts/update_economic_calendar.py
# ---------------------------------------------------------------------------


@pytest.mark.asyncio
async def test_update_economic_calendar_all_sources(monkeypatch) -> None:
    src_dir = str(REPO_ROOT / "src")
    monkeypatch.setattr(sys, "path", [p for p in sys.path if p != src_dir])
    mod = _load_script(monkeypatch, "update_economic_calendar")

    import monika.infrastructure.data_ingestion.scrapers.calendar.calendar_finnhub as fh_mod
    import monika.infrastructure.data_ingestion.scrapers.calendar.calendar_forexfactory as ff_mod
    import monika.infrastructure.data_ingestion.scrapers.calendar.calendar_investing as inv_mod
    import monika.infrastructure.database.adapters as ad_mod
    import monika.infrastructure.database.db as db_mod

    async def _init():
        return None

    async def _close():
        return None

    async def _save(sess, evs):
        return len(evs)

    monkeypatch.setattr(db_mod, "init_db", _init)
    monkeypatch.setattr(db_mod, "close_db", _close)
    monkeypatch.setattr(ad_mod, "batch_save_calendar", _save)

    class _VerifySess:
        def __init__(self, cfg_val):
            self._iter = iter(
                [
                    _Result(scalar_val=cfg_val),
                    _Result(scalar_val=10),
                    _Result(scalar_val=3),
                    _Result(scalar_val="2026-01-10"),
                    _Result(scalar_val="2026-01-01"),
                ]
            )

        async def execute(self, stmt):
            return next(self._iter)

    def _make_gs(cfg_val):
        @asynccontextmanager
        async def _gs():
            yield _VerifySess(cfg_val)

        return _gs

    # 1. Tier 1 ForexFactory direct succeeds (Investing stays dormant)
    monkeypatch.setattr(ff_mod, "fetch_forexfactory_feed_direct", lambda ignore_cache=True: [{"event": "NFP"}])
    monkeypatch.setattr(db_mod, "get_session", _make_gs(SimpleNamespace(value="2026-01-01")))
    res1 = await mod.update_calendar(headless=True)
    assert res1["status"] == "success" and res1["source"] == "forexfactory"

    # 2. Tier 1 raises -> Tier 2 Finnhub async succeeds
    def _ff_raise(ignore_cache=True):
        raise RuntimeError("ff err")

    class _FHAsync:
        async def afetch_today_events(self):
            return [{"event": "GDP"}]

    monkeypatch.setattr(ff_mod, "fetch_forexfactory_feed_direct", _ff_raise)
    monkeypatch.setattr(fh_mod, "FinnhubCalendarScraper", _FHAsync)
    monkeypatch.setattr(db_mod, "get_session", _make_gs(None))
    res2 = await mod.update_calendar()
    assert res2["source"] == "finnhub"

    # 3. Tier 1 empty, Tier 2 Finnhub sync succeeds
    class _FHSync:
        def fetch_today_events(self):
            return [{"event": "PMI"}]

    monkeypatch.setattr(ff_mod, "fetch_forexfactory_feed_direct", lambda ignore_cache=True: [])
    monkeypatch.setattr(fh_mod, "FinnhubCalendarScraper", _FHSync)
    monkeypatch.setattr(db_mod, "get_session", _make_gs(None))
    res3 = await mod.update_calendar()
    assert res3["source"] == "finnhub"

    # 4. Tier 1 empty, Tier 2 raises -> Tier 3 Investing (lazy_browser=True) succeeds
    seen_inv_kwargs: list[dict] = []

    class _InvOk:
        def __init__(self, **kw):
            seen_inv_kwargs.append(kw)

        def fetch_events(self, fast_mode=False):
            return [{"event": "CPI"}]

        def close(self):
            pass

    class _FHFail:
        def fetch_today_events(self):
            raise RuntimeError("fh err")

    monkeypatch.setattr(fh_mod, "FinnhubCalendarScraper", _FHFail)
    monkeypatch.setattr(inv_mod, "InvestingCalendarScraper", _InvOk)
    monkeypatch.setattr(db_mod, "get_session", _make_gs(None))
    res4 = await mod.update_calendar(headless=True)
    assert res4["status"] == "success" and res4["source"] == "investing"
    assert seen_inv_kwargs == [{"headless": True, "lazy_browser": True}]

    # 5. All fail (FF empty, Finnhub empty, Investing raises) & Investing empty
    class _InvFail(_InvOk):
        def fetch_events(self, fast_mode=False):
            raise RuntimeError("blocked")

    class _FHEmpty:
        def fetch_today_events(self):
            return []

    monkeypatch.setattr(fh_mod, "FinnhubCalendarScraper", _FHEmpty)
    monkeypatch.setattr(inv_mod, "InvestingCalendarScraper", _InvFail)
    res5 = await mod.update_calendar()
    assert res5["status"] == "failed"

    class _InvEmpty(_InvOk):
        def fetch_events(self, fast_mode=False):
            return []

    monkeypatch.setattr(inv_mod, "InvestingCalendarScraper", _InvEmpty)
    res6 = await mod.update_calendar()
    assert res6["status"] == "failed"


def test_update_economic_calendar_main_and_guard(monkeypatch) -> None:
    mod = _load_script(monkeypatch, "update_economic_calendar")

    async def _ok(headless=True):
        return {"status": "success"}

    async def _fail(headless=True):
        return {"status": "failed"}

    monkeypatch.setattr(mod, "update_calendar", _ok)
    monkeypatch.setattr(sys, "argv", ["update_economic_calendar.py", "--headed"])
    with pytest.raises(SystemExit) as exc0:
        mod.main()
    assert exc0.value.code == 0

    monkeypatch.setattr(mod, "update_calendar", _fail)
    monkeypatch.setattr(sys, "argv", ["update_economic_calendar.py"])
    with pytest.raises(SystemExit) as exc1:
        mod.main()
    assert exc1.value.code == 1

    # __main__ guard
    import monika.infrastructure.data_ingestion.scrapers.calendar.calendar_finnhub as fh_mod
    import monika.infrastructure.data_ingestion.scrapers.calendar.calendar_forexfactory as ff_mod
    import monika.infrastructure.data_ingestion.scrapers.calendar.calendar_investing as inv_mod
    import monika.infrastructure.database.db as db_mod

    async def _noop():
        return None

    class _Empty:
        def __init__(self, *a, **kw):
            pass

        def fetch_events(self, **kw):
            return []

        def fetch_feed_events(self, **kw):
            return []

        def fetch_today_events(self):
            return []

        def close(self):
            pass

    monkeypatch.setattr(db_mod, "init_db", _noop)
    monkeypatch.setattr(db_mod, "close_db", _noop)
    monkeypatch.setattr(ff_mod, "fetch_forexfactory_feed_direct", lambda **_kw: [])
    monkeypatch.setattr(inv_mod, "InvestingCalendarScraper", _Empty)
    monkeypatch.setattr(fh_mod, "FinnhubCalendarScraper", _Empty)
    src_dir = str(REPO_ROOT / "src")
    monkeypatch.setattr(sys, "path", [p for p in sys.path if p != src_dir])
    monkeypatch.setattr(sys, "argv", ["update_economic_calendar.py"])
    with pytest.raises(SystemExit) as exc2:
        runpy.run_path(str(SCRIPTS_DIR / "update_economic_calendar.py"), run_name="__main__")
    assert exc2.value.code == 1
