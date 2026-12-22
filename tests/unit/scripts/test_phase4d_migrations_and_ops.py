"""Phase 4D unit tests for migration, recovery, and ops sync scripts."""

from __future__ import annotations

from contextlib import asynccontextmanager
import importlib
from pathlib import Path
import runpy
import sqlite3
import sys
from types import SimpleNamespace

import pandas as pd
import pytest

REPO_ROOT = Path(__file__).resolve().parents[3]
SCRIPTS_DIR = REPO_ROOT / "scripts"


def _load_script(monkeypatch, module_name: str, extra_dir: Path | None = None):
    src_dir = str(REPO_ROOT / "src")
    if src_dir not in sys.path:
        monkeypatch.setattr(sys, "path", [src_dir, *sys.path])
    target_dir = str(extra_dir or SCRIPTS_DIR)
    if target_dir not in sys.path:
        monkeypatch.setattr(sys, "path", [target_dir, *sys.path])
    mod = importlib.import_module(module_name)
    return importlib.reload(mod)


class _ScalarResult:
    def __init__(self, scalar_val=None, items=None):
        self._scalar = scalar_val
        self._items = list(items or [])

    def scalar_one_or_none(self):
        return self._scalar

    def scalars(self):
        return self

    def all(self):
        return self._items


# ---------------------------------------------------------------------------
# 1. scripts/migrate_runtime_home.py
# ---------------------------------------------------------------------------


def test_migrate_runtime_home_all_branches(monkeypatch, tmp_path: Path, capsys) -> None:
    src_dir = str(REPO_ROOT / "src")
    monkeypatch.setattr(sys, "path", [p for p in sys.path if p != src_dir])
    mod = _load_script(monkeypatch, "migrate_runtime_home")

    repo = tmp_path / "repo"
    target = tmp_path / "monika_home"
    monkeypatch.setattr(mod, "REPO_ROOT", repo)

    # Empty repo (no data/, no logs/)
    monkeypatch.setattr(sys, "argv", ["migrate_runtime_home.py", "--target", str(target), "--dry-run"])
    mod.main()
    assert "Total files migrated: 0" in capsys.readouterr().out

    # data/ exists without sessions/ or logs/
    (repo / "data").mkdir(parents=True)
    (repo / "data" / "only.txt").write_text("x", encoding="utf-8")
    mod.main()
    assert "[DRY-RUN] Would copy" in capsys.readouterr().out

    # Populate data/, data/sessions/, logs/, plus skipped entries
    (repo / "data" / "sessions" / "nested").mkdir(parents=True, exist_ok=True)
    (repo / "data" / ".gitkeep").write_text("", encoding="utf-8")
    (repo / "data" / "README.md").write_text("docs", encoding="utf-8")
    (repo / "data" / "state.json").write_text('{"ok": true}', encoding="utf-8")
    (repo / "data" / "empty.bin").write_bytes(b"")
    (repo / "data" / "sessions" / "nested" / "cookie.txt").write_text("abc", encoding="utf-8")
    (repo / "logs").mkdir()
    (repo / "logs" / "app.log").write_text("line1\n", encoding="utf-8")

    # Dry-run with populated files
    monkeypatch.setattr(sys, "argv", ["migrate_runtime_home.py", "--target", str(target), "--dry-run"])
    mod.main()
    out_dry = capsys.readouterr().out
    assert "[DRY-RUN] Would copy" in out_dry
    assert not (target / "data" / "state.json").exists()

    # Active copy via MONIKA_HOME env var
    monkeypatch.setenv("MONIKA_HOME", str(target))
    monkeypatch.setattr(sys, "argv", ["migrate_runtime_home.py"])
    mod.main()
    assert (target / "data" / "state.json").read_text(encoding="utf-8") == '{"ok": true}'
    assert (target / "data" / "sessions" / "nested" / "cookie.txt").read_text(encoding="utf-8") == "abc"
    assert (target / "logs" / "app.log").read_text(encoding="utf-8") == "line1\n"

    # Hash mismatch raises ValueError
    hashes = iter(["aaa", "bbb"])
    monkeypatch.setattr(mod, "compute_sha256", lambda p: next(hashes))
    with pytest.raises(ValueError, match="Integrity check failed"):
        mod.copy_with_verification(repo / "data" / "state.json", target / "data" / "fail.json", dry_run=False)


def test_migrate_runtime_home_main_guard(monkeypatch, tmp_path: Path, capsys) -> None:
    import monika.core.paths as paths_mod

    monkeypatch.setattr(paths_mod, "REPO_ROOT", tmp_path)
    monkeypatch.setattr(paths_mod, "get_default_monika_home", lambda: tmp_path / "home")
    monkeypatch.delenv("MONIKA_HOME", raising=False)
    src_dir = str(REPO_ROOT / "src")
    monkeypatch.setattr(sys, "path", [p for p in sys.path if p != src_dir])
    monkeypatch.setattr(sys, "argv", ["migrate_runtime_home.py", "--dry-run"])
    runpy.run_path(str(SCRIPTS_DIR / "migrate_runtime_home.py"), run_name="__main__")
    assert "Migration completed successfully!" in capsys.readouterr().out


# ---------------------------------------------------------------------------
# 2. scripts/migrate_sqlite_to_canonical.py
# ---------------------------------------------------------------------------


def _seed_sqlite_dbs(data_dir: Path) -> None:
    cron = sqlite3.connect(str(data_dir / "universal_cron.db"))
    cron.execute(
        "CREATE TABLE cron_jobs (job_id TEXT, name TEXT, schedule_expression TEXT, prompt TEXT, target_delivery TEXT, next_run_at REAL, last_run_at REAL, last_exit_code INTEGER)"
    )
    cron.execute("INSERT INTO cron_jobs VALUES ('j1', 'n1', '* * * * *', 'p', 'tg', 1.0, 2.0, 0)")
    cron.execute("CREATE TABLE outbox_deliveries (delivery_id TEXT, job_id TEXT, channel TEXT, payload TEXT)")
    cron.execute("INSERT INTO outbox_deliveries VALUES ('d1', 'j1', 'tg', 'hi')")
    cron.commit()
    cron.close()

    gw = sqlite3.connect(str(data_dir / "gateway_delivery_ledger.db"))
    gw.execute(
        "CREATE TABLE delivery_records (idempotency_key TEXT, platform TEXT, recipient_id TEXT, payload_hash TEXT, delivered_at REAL)"
    )
    gw.execute("INSERT INTO delivery_records VALUES ('k1', 'telegram', '123', 'abc', 10.0)")
    gw.commit()
    gw.close()

    sess = sqlite3.connect(str(data_dir / "session_db.sqlite"))
    sess.execute("CREATE TABLE tool_records (session_id TEXT, turn_ordinal INT, tool_name TEXT, created_at REAL)")
    sess.execute("INSERT INTO tool_records VALUES ('s1', 1, 'read', 5.0)")
    sess.commit()
    sess.close()

    deliv = sqlite3.connect(str(data_dir / "deliveries.db"))
    deliv.execute(
        "CREATE TABLE scheduled_jobs (job_id TEXT, name TEXT, interval_seconds REAL, last_run REAL, next_run REAL)"
    )
    deliv.execute("INSERT INTO scheduled_jobs VALUES ('sj1', 'sched', 60.0, 1.0, 2.0)")
    deliv.commit()
    deliv.close()


@pytest.mark.asyncio
async def test_migrate_sqlite_to_canonical_all_branches(monkeypatch, tmp_path: Path, capsys) -> None:
    src_dir = str(REPO_ROOT / "src")
    monkeypatch.setattr(sys, "path", [p for p in sys.path if p != src_dir])
    mod = _load_script(monkeypatch, "migrate_sqlite_to_canonical")

    # Missing DB and missing table
    assert mod._read_sqlite_rows(tmp_path / "missing.db", "t") == []
    empty_db = tmp_path / "empty.db"
    sqlite3.connect(str(empty_db)).close()
    assert mod._read_sqlite_rows(empty_db, "missing_table") == []

    data_dir = tmp_path / "data"
    data_dir.mkdir()
    _seed_sqlite_dbs(data_dir)

    # Dry-run
    counts_dry = await mod.migrate_operational_data(data_dir, confirm=False)
    assert counts_dry["cron_jobs"] == 1

    # Confirm=True with two passes: first inserts (None), second skips (existing)
    added: list[object] = []

    class _FakeSession:
        def __init__(self, existing: bool):
            self.existing = existing
            self.committed = False

        async def get(self, model, pk):
            return object() if self.existing else None

        async def execute(self, stmt):
            return _ScalarResult(scalar_val=1 if self.existing else None)

        def add(self, obj):
            added.append(obj)

        async def commit(self):
            self.committed = True

    for already_exists in (False, True):
        fake_sess = _FakeSession(already_exists)

        @asynccontextmanager
        async def _fake_get_session():
            yield fake_sess

        monkeypatch.setattr(mod, "get_session", _fake_get_session)
        await mod.migrate_operational_data(data_dir, confirm=True)
        assert fake_sess.committed

    assert len(added) == 5

    # backfill_numeric_fields: 1st table succeeds, subsequent fail
    calls = {"n": 0}

    class _FakeConn:
        async def execute(self, stmt):
            calls["n"] += 1
            if calls["n"] > 1:
                raise RuntimeError("no table")

    class _FakeEng:
        @asynccontextmanager
        async def begin(self):
            yield _FakeConn()

        async def dispose(self):
            return None

    monkeypatch.setattr(mod, "get_engine", lambda: _FakeEng())
    await mod.backfill_numeric_fields()
    assert "Skipped backfill" in capsys.readouterr().out

    # main() dry-run and --confirm
    monkeypatch.setattr("monika.core.paths.get_data_dir", lambda: data_dir)
    monkeypatch.setattr(sys, "argv", ["migrate_sqlite_to_canonical.py"])
    await mod.main()
    assert "DRY-RUN PREVIEW" in capsys.readouterr().out

    @asynccontextmanager
    async def _noop_sess():
        yield _FakeSession(True)

    monkeypatch.setattr(mod, "get_session", _noop_sess)
    monkeypatch.setattr(sys, "argv", ["migrate_sqlite_to_canonical.py", "--confirm"])
    await mod.main()
    assert "Migration completed successfully!" in capsys.readouterr().out


def test_migrate_sqlite_main_guard(monkeypatch, tmp_path: Path, capsys) -> None:
    import monika.core.paths as paths_mod

    monkeypatch.setattr(paths_mod, "get_data_dir", lambda: tmp_path)
    src_dir = str(REPO_ROOT / "src")
    monkeypatch.setattr(sys, "path", [p for p in sys.path if p != src_dir])
    monkeypatch.setattr(sys, "argv", ["migrate_sqlite_to_canonical.py"])
    runpy.run_path(str(SCRIPTS_DIR / "migrate_sqlite_to_canonical.py"), run_name="__main__")
    assert "DRY-RUN PREVIEW" in capsys.readouterr().out


# ---------------------------------------------------------------------------
# 3. scripts/heal_kill_switch_state.py
# ---------------------------------------------------------------------------


@pytest.mark.asyncio
async def test_heal_kill_switch_state_all_branches(monkeypatch, tmp_path: Path) -> None:
    src_dir = str(REPO_ROOT / "src")
    monkeypatch.setattr(sys, "path", [p for p in sys.path if p != src_dir])
    mod = _load_script(monkeypatch, "heal_kill_switch_state")

    import monika.core.paths as paths_mod

    monkeypatch.setattr(paths_mod, "DATA_DIR", tmp_path)
    flag_path = tmp_path / "kill_switch.flag"

    # Case 1: dry_run=True with open pos, open paper, existing cfg, paused risk, disk flag
    pos = SimpleNamespace(id=1, symbol="EURUSD", direction="buy", status="open", closed_at=None, exit_reason=None)
    paper = SimpleNamespace(id=2, symbol="XAUUSD", status="open", closed_at=None, exit_reason=None)
    cfg = SimpleNamespace(key="kill_switch", value="true")
    risk = SimpleNamespace(date="2026-01-01", trading_paused=True, reason="dd")
    flag_path.write_text("1", encoding="utf-8")

    class _FakeSession:
        def __init__(self, responses):
            self._responses = iter(responses)
            self.added = []
            self.committed = False

        async def execute(self, stmt):
            return next(self._responses)

        def add(self, obj):
            self.added.append(obj)

        async def commit(self):
            self.committed = True

    s_dry = _FakeSession(
        [
            _ScalarResult(items=[pos]),
            _ScalarResult(items=[paper]),
            _ScalarResult(scalar_val=cfg),
            _ScalarResult(scalar_val=None),
            _ScalarResult(scalar_val=None),
            _ScalarResult(scalar_val=None),
            _ScalarResult(scalar_val=None),
            _ScalarResult(scalar_val=None),
            _ScalarResult(items=[risk]),
        ]
    )

    @asynccontextmanager
    async def _sess_dry():
        yield s_dry

    monkeypatch.setattr(mod, "get_session", _sess_dry)
    await mod.heal(dry_run=True)
    assert not s_dry.committed
    assert flag_path.exists()

    # Case 2: dry_run=False with empty lists, no flag, then with flag present + unlink ok
    s_exec = _FakeSession(
        [
            _ScalarResult(items=[]),
            _ScalarResult(items=[]),
            *([_ScalarResult(scalar_val=None)] * 6),
            _ScalarResult(items=[]),
        ]
    )

    @asynccontextmanager
    async def _sess_exec():
        yield s_exec

    monkeypatch.setattr(mod, "get_session", _sess_exec)
    await mod.heal(dry_run=False)
    assert s_exec.committed
    assert not flag_path.exists()

    # Case 3: dry_run=False with flag unlink raising error
    flag_path.write_text("1", encoding="utf-8")
    monkeypatch.setattr(Path, "unlink", lambda self, missing_ok=False: (_ for _ in ()).throw(PermissionError("locked")))
    s_err = _FakeSession(
        [
            _ScalarResult(items=[]),
            _ScalarResult(items=[]),
            *([_ScalarResult(scalar_val=None)] * 6),
            _ScalarResult(items=[]),
        ]
    )

    @asynccontextmanager
    async def _sess_err():
        yield s_err

    monkeypatch.setattr(mod, "get_session", _sess_err)
    await mod.heal(dry_run=False)
    assert s_err.committed


def test_heal_kill_switch_main_and_guard(monkeypatch, tmp_path: Path) -> None:
    import monika.core.paths as paths_mod
    import monika.infrastructure.database.db as db_mod

    monkeypatch.setattr(paths_mod, "DATA_DIR", tmp_path)

    class _MinSession:
        async def execute(self, stmt):
            return _ScalarResult(scalar_val=None, items=[])

        def add(self, obj):
            return None

        async def commit(self):
            return None

    @asynccontextmanager
    async def _min_get_session():
        yield _MinSession()

    monkeypatch.setattr(db_mod, "get_session", _min_get_session)
    src_dir = str(REPO_ROOT / "src")
    monkeypatch.setattr(sys, "path", [p for p in sys.path if p != src_dir])
    monkeypatch.setattr(sys, "argv", ["heal_kill_switch_state.py"])
    runpy.run_path(str(SCRIPTS_DIR / "heal_kill_switch_state.py"), run_name="__main__")
    assert not (tmp_path / "kill_switch.flag").exists()


# ---------------------------------------------------------------------------
# 4. scripts/reset_paper_trades.py
# ---------------------------------------------------------------------------


@pytest.mark.asyncio
async def test_reset_paper_trades_all_branches(monkeypatch, tmp_path: Path, capsys) -> None:
    src_dir = str(REPO_ROOT / "src")
    monkeypatch.setattr(sys, "path", [p for p in sys.path if p != src_dir])
    mod = _load_script(monkeypatch, "reset_paper_trades")

    import dotenv
    import monika.infrastructure.database.cleanup as cleanup_mod
    import monika.infrastructure.database.db as db_mod

    monkeypatch.setattr(dotenv, "load_dotenv", lambda *a, **kw: True)

    class _FakeSess:
        def __init__(self, scalar_vals, exec_vals):
            self._scalars = iter(scalar_vals)
            self._execs = iter(exec_vals)

        async def scalar(self, stmt):
            return next(self._scalars)

        async def execute(self, stmt):
            return next(self._execs)

    # Dry-run with risk_row = None
    sess_dry = _FakeSess(
        [3, 1, 2, 0, 0, 0],
        [_ScalarResult(scalar_val=None), _ScalarResult(scalar_val=None)],
    )

    @asynccontextmanager
    async def _maker_dry():
        yield sess_dry

    monkeypatch.setattr(db_mod, "AsyncSessionLocal", _maker_dry)
    monkeypatch.setattr(sys, "argv", ["reset_paper_trades.py"])
    await mod.main()
    assert "DRY-RUN / PREVIEW MODE" in capsys.readouterr().out

    # --confirm with backup_file present & risk rows present
    sess_exec = _FakeSess(
        [3, 1, 2, 0, 0, 0, 0, 0],
        [
            _ScalarResult(scalar_val=SimpleNamespace(trading_paused=True)),
            _ScalarResult(scalar_val='["EURUSD"]'),
            _ScalarResult(scalar_val=SimpleNamespace(trading_paused=False)),
        ],
    )

    @asynccontextmanager
    async def _maker_exec():
        yield sess_exec

    async def _fake_reset(session, create_backup: bool, unlock_all: bool):
        return {
            "backup_file": str(tmp_path / "b.json") if create_backup else None,
            "paper_trades_deleted": 3,
            "positions_deleted": 1,
            "signals_deleted": 2,
            "reflections_deleted": 0,
            "autopsies_deleted": 0,
            "flash_crash_blocks_deleted": 0,
            "symbols_unsuspended": ["EURUSD"],
            "adaptive_thresholds_reset": 1,
        }

    monkeypatch.setattr(db_mod, "AsyncSessionLocal", _maker_exec)
    monkeypatch.setattr(cleanup_mod, "reset_paper_trading_history", _fake_reset)
    monkeypatch.setattr(sys, "argv", ["reset_paper_trades.py", "--confirm"])
    await mod.main()
    out = capsys.readouterr().out
    assert "Backup tersimpan di" in out

    # --confirm --no-backup (no backup_file, risk_after None)
    sess_nb = _FakeSess(
        [0, 0, 0, 0, 0, 0, 0, 0],
        [_ScalarResult(scalar_val=None), _ScalarResult(scalar_val=None), _ScalarResult(scalar_val=None)],
    )

    @asynccontextmanager
    async def _maker_nb():
        yield sess_nb

    monkeypatch.setattr(db_mod, "AsyncSessionLocal", _maker_nb)
    monkeypatch.setattr(sys, "argv", ["reset_paper_trades.py", "--confirm", "--no-backup"])
    await mod.main()
    assert "Backup tersimpan di" not in capsys.readouterr().out


def test_reset_paper_trades_main_guard(monkeypatch, capsys) -> None:
    import dotenv
    import monika.infrastructure.database.db as db_mod

    monkeypatch.setattr(dotenv, "load_dotenv", lambda *a, **kw: True)

    class _MinSess:
        async def scalar(self, stmt):
            return 0

        async def execute(self, stmt):
            return _ScalarResult(scalar_val=None)

    @asynccontextmanager
    async def _maker():
        yield _MinSess()

    monkeypatch.setattr(db_mod, "AsyncSessionLocal", _maker)
    src_dir = str(REPO_ROOT / "src")
    monkeypatch.setattr(sys, "path", [p for p in sys.path if p != src_dir])
    monkeypatch.setattr(sys, "argv", ["reset_paper_trades.py"])
    runpy.run_path(str(SCRIPTS_DIR / "reset_paper_trades.py"), run_name="__main__")
    assert "DRY-RUN / PREVIEW MODE" in capsys.readouterr().out


# ---------------------------------------------------------------------------
# 5. scripts/ops/sync_deep_history_mt5.py
# ---------------------------------------------------------------------------


def _install_fake_mt5(monkeypatch) -> SimpleNamespace:
    fake_mt5 = SimpleNamespace(
        TIMEFRAME_D1=16408,
        TIMEFRAME_H4=16388,
        TIMEFRAME_H1=16385,
        TIMEFRAME_M15=15,
        initialize=lambda: False,
        last_error=lambda: (-1, "blocked"),
        shutdown=lambda: None,
        copy_rates_from_pos=lambda *args: None,
    )
    monkeypatch.setitem(sys.modules, "MetaTrader5", fake_mt5)
    return fake_mt5


@pytest.mark.asyncio
async def test_sync_deep_history_mt5_all_branches(monkeypatch) -> None:
    _install_fake_mt5(monkeypatch)
    src_dir = str(REPO_ROOT / "src")
    monkeypatch.setattr(sys, "path", [p for p in sys.path if p != src_dir])
    mod = _load_script(monkeypatch, "sync_deep_history_mt5", extra_dir=SCRIPTS_DIR / "ops")

    # upsert_candles empty & non-empty
    class _Sess:
        def __init__(self):
            self.committed = False

        async def execute(self, stmt):
            return SimpleNamespace(rowcount=1)

        async def commit(self):
            self.committed = True

    s = _Sess()
    assert await mod.upsert_candles(s, []) == 0
    assert (
        await mod.upsert_candles(
            s,
            [
                {
                    "symbol": "EURUSD",
                    "timeframe": "H1",
                    "timestamp": pd.Timestamp.now("UTC").to_pydatetime(),
                    "canonical_timestamp": pd.Timestamp.now("UTC").to_pydatetime(),
                    "open": 1.0,
                    "high": 1.1,
                    "low": 0.9,
                    "close": 1.05,
                    "volume": 10.0,
                }
            ],
        )
        == 1
    )
    assert s.committed

    @asynccontextmanager
    async def _get_sess():
        yield s

    monkeypatch.setattr(mod, "get_session", _get_sess)

    # sync_symbol_tf: empty rates, dry-run, confirm=True
    monkeypatch.setattr(mod.mt5, "copy_rates_from_pos", lambda sym, tf, pos, cnt: None)
    assert await mod.sync_symbol_tf("EURUSD", "H1", 1, 10, confirm=False) == 0

    rates = [{"time": 1700000000, "open": 1.0, "high": 1.1, "low": 0.9, "close": 1.05, "tick_volume": 50}]
    monkeypatch.setattr(mod.mt5, "copy_rates_from_pos", lambda sym, tf, pos, cnt: rates)
    assert await mod.sync_symbol_tf("EURUSD", "H1", 1, 10, confirm=False) == 1
    assert await mod.sync_symbol_tf("EURUSD", "H1", 1, 10, confirm=True) == 1

    # main(): initialize fails -> SystemExit(1)
    monkeypatch.setattr(sys, "argv", ["sync_deep_history_mt5.py"])
    monkeypatch.setattr(mod.mt5, "initialize", lambda: False)
    monkeypatch.setattr(mod.mt5, "last_error", lambda: (-1, "err"))
    with pytest.raises(SystemExit) as exc:
        await mod.main()
    assert exc.value.code == 1

    # main(): initialize succeeds, 1 symbol/1 tf
    shutdown_called = []
    monkeypatch.setattr(mod.mt5, "initialize", lambda: True)
    monkeypatch.setattr(mod.mt5, "shutdown", lambda: shutdown_called.append(True))
    monkeypatch.setattr(mod, "SYMBOLS", ["EURUSD"])
    monkeypatch.setattr(mod, "TF_SPECS", [("H1", 1, 10)])
    monkeypatch.setattr(sys, "argv", ["sync_deep_history_mt5.py", "--confirm"])
    await mod.main()
    assert shutdown_called == [True]


def test_sync_deep_history_mt5_main_guard(monkeypatch) -> None:
    _install_fake_mt5(monkeypatch)
    src_dir = str(REPO_ROOT / "src")
    monkeypatch.setattr(sys, "path", [p for p in sys.path if p != src_dir])
    monkeypatch.setattr(sys, "argv", ["sync_deep_history_mt5.py"])
    with pytest.raises(SystemExit) as exc:
        runpy.run_path(str(SCRIPTS_DIR / "ops" / "sync_deep_history_mt5.py"), run_name="__main__")
    assert exc.value.code == 1


@pytest.mark.asyncio
async def test_heal_kill_switch_reconciliation_and_backfill_all_branches(monkeypatch, tmp_path: Path) -> None:
    """Cover OHLCV/MT5 deal reconciliation, paper settlement, and --backfill-unreconciled branches at 100%."""
    from datetime import datetime, timedelta, timezone
    import monika.core.paths as paths_mod

    mod = _load_script(monkeypatch, "heal_kill_switch_state")
    now = datetime(2026, 12, 3, 12, 0, tzinfo=timezone.utc)
    naive_open = datetime(2026, 12, 3, 10, 0)
    monkeypatch.setattr(mod.clock, "now", lambda: now)
    monkeypatch.setattr(mod, "load_settings", lambda: {"paper_trading": {"initial_balance": 10000.0}})
    monkeypatch.setattr(paths_mod, "DATA_DIR", tmp_path)

    # Pure helpers: _resolve_latest_ohlcv_close & _compute_hours
    class _ScalarSess:
        def __init__(self, vals):
            self._vals = iter(vals)

        async def scalar(self, _stmt):
            return next(self._vals)

    s_ohlcv = _ScalarSess([None, True, -5.0, "not-a-number", 1.15])
    assert await mod._resolve_latest_ohlcv_close(s_ohlcv, "EURUSD", now) is None
    assert await mod._resolve_latest_ohlcv_close(s_ohlcv, "EURUSD", now) is None
    assert await mod._resolve_latest_ohlcv_close(s_ohlcv, "EURUSD", now) is None
    assert await mod._resolve_latest_ohlcv_close(s_ohlcv, "EURUSD", now) is None
    assert await mod._resolve_latest_ohlcv_close(s_ohlcv, "EURUSD", now) == pytest.approx(1.15)
    assert mod._compute_hours(None, now) is None
    assert mod._compute_hours(naive_open, now) == pytest.approx(2.0)

    # _build_mt5_client offline, online success, and import/init exception fallback
    assert mod._build_mt5_client(True) is None
    import monika.infrastructure.brokers.mt5.client as mt5_client_mod

    monkeypatch.setattr(mt5_client_mod, "MT5Client", lambda settings=None: SimpleNamespace(tag="ok"))
    assert mod._build_mt5_client(False).tag == "ok"

    def _boom_client(settings=None):
        raise RuntimeError("mt5 init fail")

    monkeypatch.setattr(mt5_client_mod, "MT5Client", _boom_client)
    assert mod._build_mt5_client(False) is None

    # _settle_paper_trade edge cases
    p_no_entry = SimpleNamespace(entry_price=None)
    await mod._settle_paper_trade(_ScalarSess([]), p_no_entry, now)
    assert getattr(p_no_entry, "accounting_status", None) is None

    p_no_risk = SimpleNamespace(
        symbol="EURUSD",
        direction="buy",
        entry_price=1.10,
        exit_price=1.11,
        initial_stop_loss=None,
        stop_loss=None,
        initial_risk_pct=None,
        risk_pct=None,
        opened_at=None,
    )
    await mod._settle_paper_trade(_ScalarSess([]), p_no_risk, now)
    assert p_no_risk.accounting_status == "unreconciled_data_healing"

    p_no_ohlcv = SimpleNamespace(
        symbol="EURUSD",
        direction="buy",
        entry_price=1.10,
        exit_price=None,
        initial_stop_loss=1.09,
        initial_risk_pct=1.0,
        opened_at=None,
    )
    await mod._settle_paper_trade(_ScalarSess([None]), p_no_ohlcv, now)
    assert p_no_ohlcv.accounting_status == "unreconciled_data_healing"

    class _DryLiveMt5:
        async def get_deal_history(self, **_kw):
            return [{"profit": 10.0, "price": 1.2, "reason": 3}]

    pos_dry_live = SimpleNamespace(
        id=9, symbol="EURUSD", direction="buy", mt5_ticket=555, is_paper=False, entry_price=1.1, opened_at=now
    )
    await mod._settle_position(
        _ScalarSess([]),
        pos_dry_live,
        now,
        mt5_client=_DryLiveMt5(),
        offline=False,
        init_bal=10000.0,
        paper_by_aid={},
        dry_run=True,
    )
    assert pos_dry_live.accounting_status == "ok"

    # Full heal(--confirm --offline --backfill-unreconciled) covering open & closed backfill rows
    added: list[object] = []
    open_paper_no_aid = SimpleNamespace(
        id=1,
        symbol="EURUSD",
        direction="buy",
        entry_price=1.10,
        exit_price=None,
        initial_stop_loss=1.09,
        initial_risk_pct=1.0,
        opened_at=naive_open,
        status="open",
        closed_at=None,
        exit_reason=None,
        pnl_pct=None,
        holding_hours=None,
        accounting_status=None,
        analysis_id=None,
    )
    open_paper_with_aid = SimpleNamespace(
        id=2,
        symbol="EURUSD",
        direction="buy",
        entry_price=1.10,
        exit_price=1.12,
        initial_stop_loss=1.09,
        initial_risk_pct=1.0,
        opened_at=now - timedelta(hours=1),
        status="open",
        closed_at=None,
        exit_reason=None,
        pnl_pct=None,
        holding_hours=None,
        accounting_status=None,
        analysis_id=501,
    )
    open_pos_live_no_entry = SimpleNamespace(
        id=10,
        symbol="EURUSD",
        direction="buy",
        mt5_ticket=None,
        is_paper=False,
        entry_price=None,
        opened_at=now,
        status="open",
        closed_at=None,
        exit_reason=None,
    )
    open_pos_paper = SimpleNamespace(
        id=11,
        symbol="EURUSD",
        direction="buy",
        mt5_ticket=None,
        is_paper=True,
        analysis_id=501,
        entry_price=1.10,
        exit_price=None,
        volume=0.1,
        opened_at=now,
        status="open",
        closed_at=None,
        exit_reason=None,
        pnl=None,
        accounting_status=None,
    )
    unrec_paper_no_aid = SimpleNamespace(
        id=3,
        symbol="GBPUSD",
        direction="sell",
        entry_price=1.25,
        exit_price=None,
        initial_stop_loss=1.26,
        initial_risk_pct=1.0,
        opened_at=now - timedelta(hours=3),
        closed_at=now,
        status="closed",
        pnl_pct=None,
        holding_hours=None,
        accounting_status=None,
        analysis_id=None,
    )
    unrec_paper_with_aid = SimpleNamespace(
        id=4,
        symbol="GBPUSD",
        direction="sell",
        entry_price=1.25,
        exit_price=1.24,
        initial_stop_loss=1.26,
        initial_risk_pct=1.0,
        opened_at=now - timedelta(hours=2),
        closed_at=now,
        status="closed",
        pnl_pct=None,
        holding_hours=None,
        accounting_status=None,
        analysis_id=601,
    )
    unrec_pos_live_ok = SimpleNamespace(
        id=20,
        symbol="BTCUSD",
        direction="buy",
        mt5_ticket=999001,
        is_paper=False,
        analysis_id=None,
        entry_price=80000.0,
        exit_price=None,
        sl=79000.0,
        tp=82000.0,
        volume=1.0,
        opened_at=now - timedelta(hours=4),
        closed_at=None,
        status="closed",
        pnl=None,
        accounting_status=None,
    )
    unrec_pos_live_nodeal = SimpleNamespace(
        id=21,
        symbol="BTCUSD",
        direction="buy",
        mt5_ticket=999002,
        is_paper=False,
        analysis_id=None,
        entry_price=80000.0,
        exit_price=None,
        sl=None,
        tp=None,
        volume=1.0,
        opened_at=now - timedelta(hours=4),
        closed_at=now,
        status="closed",
        pnl=None,
        accounting_status=None,
    )
    unrec_pos_live_err = SimpleNamespace(
        id=22,
        symbol="USDJPY",
        direction="buy",
        mt5_ticket=999003,
        is_paper=False,
        analysis_id=None,
        entry_price=150.0,
        exit_price=None,
        opened_at=None,
        closed_at=now,
        status="closed",
        pnl=None,
        accounting_status=None,
    )
    unrec_pos_paper_nopx = SimpleNamespace(
        id=23,
        symbol="XAUUSD",
        direction="buy",
        mt5_ticket=None,
        is_paper=True,
        analysis_id=None,
        entry_price=2600.0,
        exit_price=None,
        volume=0.1,
        opened_at=now,
        closed_at=now,
        status="closed",
        pnl=None,
        accounting_status=None,
    )

    class _FakeMt5Client:
        async def get_deal_history(self, *, ticket=None, **_kw):
            if ticket == 999001:
                return [{"profit": 250.0, "price": 81500.0, "reason": 3}]
            if ticket == 999002:
                return []
            raise RuntimeError("rpc err")

    monkeypatch.setattr(mod, "_build_mt5_client", lambda offline: None if offline else _FakeMt5Client())

    class _BackfillSess:
        def __init__(self):
            self._execs = iter(
                [
                    _ScalarResult(items=[open_pos_live_no_entry, open_pos_paper]),
                    _ScalarResult(items=[open_paper_no_aid, open_paper_with_aid]),
                    _ScalarResult(items=[unrec_paper_no_aid, unrec_paper_with_aid]),
                    _ScalarResult(
                        items=[unrec_pos_live_ok, unrec_pos_live_nodeal, unrec_pos_live_err, unrec_pos_paper_nopx]
                    ),
                    _ScalarResult(scalar_val=None),
                    _ScalarResult(scalar_val=None),
                    _ScalarResult(scalar_val=None),
                    _ScalarResult(scalar_val=None),
                    _ScalarResult(scalar_val=None),
                    _ScalarResult(scalar_val=None),
                    _ScalarResult(items=[]),
                ]
            )
            self._scalars = iter([1.11, 1.23, None])
            self.committed = False

        async def execute(self, _stmt):
            return next(self._execs)

        async def scalar(self, _stmt):
            return next(self._scalars)

        def add(self, obj):
            added.append(obj)

        async def commit(self):
            self.committed = True

    sess = _BackfillSess()

    @asynccontextmanager
    async def _get_sess():
        yield sess

    monkeypatch.setattr(mod, "get_session", _get_sess)
    await mod.heal(dry_run=False, offline=False, backfill_unreconciled=True)
    assert sess.committed is True
    assert open_paper_no_aid.pnl_pct == pytest.approx(1.0)
    assert open_pos_paper.accounting_status == "ok"
    assert open_pos_paper.pnl == pytest.approx(200.0)
    assert unrec_paper_no_aid.accounting_status == "ok"
    assert unrec_pos_live_ok.pnl == pytest.approx(250.0)
    assert unrec_pos_live_ok.exit_price == pytest.approx(81500.0)
    assert unrec_pos_live_ok.accounting_status == "ok"
    assert unrec_pos_live_nodeal.accounting_status == "unreconciled_data_healing"
    assert unrec_pos_live_err.accounting_status == "unreconciled_data_healing"
    assert unrec_pos_paper_nopx.accounting_status == "unreconciled_data_healing"
    assert any(isinstance(x, mod.TradeOutcome) and x.position_id == 20 for x in added)


def test_heal_kill_switch_cli_flags_forwarding(monkeypatch) -> None:
    """Verify heal_kill_switch_state CLI forwards --confirm, --offline, and --backfill-unreconciled."""
    mod = _load_script(monkeypatch, "heal_kill_switch_state")
    called_args: list[tuple[bool, bool, bool]] = []

    async def _fake_heal(*, dry_run: bool = True, offline: bool = False, backfill_unreconciled: bool = False):
        called_args.append((dry_run, offline, backfill_unreconciled))

    monkeypatch.setattr(mod, "heal", _fake_heal)
    monkeypatch.setattr(sys, "argv", ["heal_kill_switch_state.py", "--confirm", "--offline", "--backfill-unreconciled"])
    mod.main()
    assert called_args == [(False, True, True)]
