"""Wave 20A tests closing remaining tot=2, cross-OS, db.py:448, and migrations/env.py:153-155 gaps."""

from __future__ import annotations

import importlib.util
import os
from pathlib import Path
import sqlite3
import subprocess
import sys
from types import SimpleNamespace
from unittest.mock import AsyncMock, MagicMock

import pandas as pd
import pytest

from monika.application.benchmark import trade_trajectory_logger as ttl_mod
from monika.application.services import pairing_service as ps_mod
from monika.infrastructure.brokers import mt5_rpc_bridge as rpc_mod
from monika.infrastructure.database import db as db_mod


def test_cross_os_trade_trajectory_win32_lock_and_pairing_nt(monkeypatch: pytest.MonkeyPatch, tmp_path: Path) -> None:
    # Covers trade_trajectory_logger.py: 55, 72 on POSIX/Ubuntu + pairing_service.py: 199->204
    calls: list[tuple[int, int]] = []
    fake_msvcrt = SimpleNamespace(
        LK_LOCK=1,
        LK_UNLCK=2,
        locking=lambda _fd, mode, size: calls.append((mode, size)),
    )
    monkeypatch.setattr(sys, "platform", "win32")
    monkeypatch.setitem(sys.modules, "msvcrt", fake_msvcrt)
    p = tmp_path / "t.jsonl"
    p.write_text("abc\n", encoding="utf-8")
    with p.open("r+", encoding="utf-8") as fh:
        with ttl_mod.file_lock(fh):
            pass
    assert calls == [(1, 1), (2, 1)]

    monkeypatch.setattr(ps_mod, "os", SimpleNamespace(name="nt", chmod=os.chmod, path=os.path))
    mgr = ps_mod.PairingManager(store_path=str(tmp_path / "pair.json"))
    out = mgr.create_pairing_request(platform="telegram", user_id="u1", username="alice")
    assert out and (tmp_path / "pairing_challenge.txt").exists()


@pytest.mark.asyncio
async def test_db_init_db_non_transient_reraises(monkeypatch: pytest.MonkeyPatch) -> None:
    # Covers db.py: 448 (raise immediately when non-transient migration error occurs)
    import alembic.command as alembic_cmd

    from monika.infrastructure.database import alembic_runner as ar_mod

    monkeypatch.setattr(db_mod, "is_running_under_test_suite", lambda: False)
    monkeypatch.setattr(db_mod, "_is_transient_db_boot_error", lambda _e: False)
    monkeypatch.setattr(ar_mod, "build_programmatic_alembic_config", lambda **_k: object())
    monkeypatch.setattr(
        alembic_cmd,
        "upgrade",
        lambda *_a, **_k: (_ for _ in ()).throw(ValueError("schema corrupt")),
    )
    monkeypatch.setattr(db_mod, "engine", SimpleNamespace(url="sqlite:///dummy.db"))
    with pytest.raises(RuntimeError, match="schema corrupt"):
        await db_mod.init_db()


@pytest.mark.asyncio
async def test_migrations_env_sqlite_connect_pragma_main_thread(
    monkeypatch: pytest.MonkeyPatch, tmp_path: Path
) -> None:
    # Covers migrations/env.py: 153-155 on main thread (avoids Linux sysmon missing aiosqlite worker thread)
    import alembic.context as alembic_ctx

    env_path = Path("src/monika/infrastructure/database/migrations/env.py")
    db_file = tmp_path / "main_mig.db"
    sqlite_url = f"sqlite+aiosqlite:///{db_file.as_posix()}"

    class _FakeCfg:
        config_file_name = None
        config_ini_section = "alembic"
        attributes: dict[str, object] = {}

        def get_main_option(self, key: str, default=None):
            return sqlite_url if key == "sqlalchemy.url" else default

        def set_main_option(self, _k: str, _v: str) -> None:
            return None

        def get_section(self, _name: str, default=None):
            return {"sqlalchemy.url": sqlite_url}

    monkeypatch.setattr(alembic_ctx, "config", _FakeCfg(), raising=False)
    monkeypatch.setattr(alembic_ctx, "is_offline_mode", lambda: True, raising=False)
    monkeypatch.setattr(alembic_ctx, "configure", lambda **_k: None, raising=False)
    monkeypatch.setattr(alembic_ctx, "begin_transaction", lambda: MagicMock(), raising=False)
    monkeypatch.setattr(alembic_ctx, "run_migrations", lambda: None, raising=False)

    spec = importlib.util.spec_from_file_location("monika_mig_env_w20a", env_path)
    assert spec is not None and spec.loader is not None
    mod = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(mod)

    listeners: list[object] = []
    real_conn = sqlite3.connect(":memory:")

    class _FakeSyncEng:
        pass

    class _FakeAsyncEng:
        dialect = SimpleNamespace(name="sqlite")
        sync_engine = _FakeSyncEng()

        def connect(self):
            class _Ctx:
                async def __aenter__(self_c):
                    return SimpleNamespace(
                        run_sync=AsyncMock(return_value=None),
                        in_transaction=lambda: False,
                        exec_driver_sql=AsyncMock(return_value=SimpleNamespace(fetchall=lambda: [])),
                    )

                async def __aexit__(self_c, *_a):
                    return None

            return _Ctx()

        async def dispose(self) -> None:
            return None

    def _capture_listen(_target, _ev_name, fn):
        listeners.append(fn)

    monkeypatch.setattr(mod, "async_engine_from_config", lambda *_a, **_k: _FakeAsyncEng())
    monkeypatch.setattr(mod.event, "listens_for", lambda tgt, ev: lambda fn: _capture_listen(tgt, ev, fn) or fn)
    await mod.run_async_migrations()
    assert len(listeners) == 1
    listeners[0](real_conn, None)
    real_conn.close()


def test_acp_worker_create_no_window_branch(monkeypatch: pytest.MonkeyPatch, tmp_path: Path) -> None:
    # Covers acp_worker.py: 452 on POSIX/Ubuntu
    from monika.infrastructure.providers.opencode import acp_worker as aw_mod

    seen_kw: list[dict[str, object]] = []

    class _FakeProc:
        stdin = SimpleNamespace(write=lambda _s: None, flush=lambda: None, close=lambda: None)
        stdout = iter(())
        stderr = iter(())

        def poll(self):
            return 0

        def terminate(self):
            return None

        def wait(self, timeout=None):
            return 0

    def _fake_factory(_cmd, **kw):
        seen_kw.append(kw)
        return _FakeProc()

    monkeypatch.setattr(subprocess, "CREATE_NO_WINDOW", 0x08000000, raising=False)
    monkeypatch.setattr(aw_mod, "find_opencode_binary", lambda *_a, **_k: "opencode")
    w = aw_mod.OpenCodeACPWorker(
        cli_path="opencode",
        process_factory=_fake_factory,
    )
    w._call_rpc_sync = lambda *_a, **_k: {"protocolVersion": 1}
    w._resolve_binary = lambda: "opencode"
    w._ensure_started()
    assert seen_kw and seen_kw[0].get("creationflags") == 0x08000000


def test_mt5_rpc_bridge_handler_without_lock(monkeypatch: pytest.MonkeyPatch) -> None:
    # Covers mt5_rpc_bridge.py: 262 (else: res = fn(*args, **kwargs) when _mt5_lock is None)
    import hashlib
    import hmac

    sent: list[dict[str, object]] = []
    monkeypatch.setattr(rpc_mod, "_send_frame", lambda _s, obj: sent.append(obj))
    nonce_holder: list[str] = []
    step = {"i": 0}

    def _fake_recv(_s):
        step["i"] += 1
        if step["i"] == 1:
            nonce = str(sent[0]["nonce"])
            nonce_holder.append(nonce)
            sig = hmac.new(b"sec", nonce.encode("utf-8"), hashlib.sha256).hexdigest()
            return {"hmac": sig}
        if step["i"] == 2:
            return {"method": "version", "args": [], "kwargs": {}}
        raise EOFError()

    monkeypatch.setattr(rpc_mod, "_recv_frame", _fake_recv)

    class _DummySrv(rpc_mod.MT5AuthenticatedRpcServer):
        def __init__(self) -> None:
            self.timeout = 1.0
            self.secret = "sec"
            self.require_client_cert = False
            self.stop_requested = False
            self.mt5_module = SimpleNamespace(version=lambda: 501)
            self._mt5_lock = None

    req = SimpleNamespace(settimeout=lambda _t: None)
    handler = rpc_mod._MT5RpcHandler.__new__(rpc_mod._MT5RpcHandler)
    handler.server = _DummySrv()
    handler.request = req
    handler.handle()
    assert any(m.get("ok") is True and m.get("result") == 501 for m in sent)


@pytest.mark.asyncio
async def test_advanced_quant_tools_account_info_error(monkeypatch: pytest.MonkeyPatch) -> None:
    # Covers advanced_quant_tools.py: 85-86
    from monika.application.analysis.tools.handlers import advanced_quant_tools as aqt_mod

    fake_cli = SimpleNamespace(
        ensure_connected=AsyncMock(return_value=True),
        get_account_info=AsyncMock(side_effect=RuntimeError("acct boom")),
    )
    out = await aqt_mod.handle_simulate_portfolio_drawdown(
        {"positions": [{"symbol": "EURUSD", "direction": "buy", "lots": 0.1, "entry": 1.1, "sl": 1.09}]},
        session=SimpleNamespace(),
        settings={"trading": {"paper_trading": {"enabled": False}}},
        mt5_client=fake_cli,
    )
    assert isinstance(out, dict)


@pytest.mark.asyncio
async def test_technicals_atr_short_and_empty_series(monkeypatch: pytest.MonkeyPatch) -> None:
    # Covers technicals.py: 185->182, 196->182
    from monika.application.analysis.tools.handlers.market_data_handlers import technicals as tech_mod
    from monika.domain.indicators import technical as ind_mod

    from monika.application.services import technical_indicator_service as tis_mod
    from monika.core.container import ServiceContainer
    from monika.domain.ports.tool_market_store_port import ToolMarketStorePort

    short_df = pd.DataFrame({"high": [1.0], "low": [0.9], "close": [0.95]})
    full_df = pd.DataFrame({"high": [1.1] * 20, "low": [1.0] * 20, "close": [1.05] * 20})
    dfs = iter([short_df, full_df])
    monkeypatch.setattr(tis_mod.TechnicalIndicatorService, "get_snapshot", AsyncMock(return_value=None))
    monkeypatch.setattr(
        tis_mod.TechnicalIndicatorService, "_load_ohlcv", AsyncMock(side_effect=lambda *_a, **_k: next(dfs))
    )
    fake_store = MagicMock(spec=ToolMarketStorePort)
    fake_store.get_latest_technical_indicator = AsyncMock(return_value=None)
    c = ServiceContainer.get_instance()
    had = c.has("tool_market_store")
    prev = c.get("tool_market_store") if had else None
    c.register_instance("tool_market_store", fake_store)
    monkeypatch.setattr(tech_mod, "candidate_symbol_aliases", lambda s, _r=None: [s, "ALT"])
    monkeypatch.setattr(ind_mod, "compute_atr", lambda *_a, **_k: pd.Series([], dtype=float))
    try:
        res = await tech_mod.handle_get_atr(
            {"symbol": "EURUSD", "timeframe": "H1", "period": 14},
            session=SimpleNamespace(),
        )
    finally:
        if had and prev is not None:
            c.register_instance("tool_market_store", prev)
    assert res["atr"] is None


@pytest.mark.asyncio
async def test_registry_schema_views_bridge_error_and_reflector_error(monkeypatch: pytest.MonkeyPatch) -> None:
    # Covers _registry_schema_views.py: 609-610 + reflector.py: 174-175
    from monika.application.analysis.memory import reflector as ref_mod
    from monika.application.analysis.tools import _registry_schema_views as rsv_mod
    from monika.application.analysis.tools import tools_definitions as td_mod

    import threading

    fake_reg = SimpleNamespace(
        _tools={},
        _aliases={},
        _lock=threading.Lock(),
        _load_builtins_on_demand=False,
        _builtins_loaded=True,
        resolve_name=lambda n: n,
        _make_fail_closed_or_executor_handler=lambda *_a, **_k: (_ for _ in ()).throw(RuntimeError("bridge boom")),
    )
    monkeypatch.setattr(td_mod, "ALL_TOOLS", [{"name": "x_tool"}])
    assert rsv_mod.get_registry_tool(fake_reg, "x_tool") is None

    refl = ref_mod.TradeReflector.__new__(ref_mod.TradeReflector)
    ana_port = SimpleNamespace(
        get_analysis_by_id=AsyncMock(side_effect=RuntimeError("ana boom")),
        get_system_config=AsyncMock(return_value=None),
    )
    monkeypatch.setattr(ref_mod, "get_analysis_data_port", lambda _s: ana_port)
    monkeypatch.setattr(ref_mod, "get_macro_data_port", lambda _s: None)
    out = await refl._fetch_enrichment_context(
        SimpleNamespace(),
        SimpleNamespace(analysis_id=1, symbol="EURUSD", position_id=None),
    )
    assert isinstance(out, dict)
