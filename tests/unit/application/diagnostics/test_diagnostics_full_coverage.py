"""Full-coverage unit tests for application/diagnostics modules."""

from __future__ import annotations

import os
import shutil
import sqlite3
import subprocess
import sys
from pathlib import Path
from types import SimpleNamespace
from typing import Any, Optional

import pytest

from monika.application.diagnostics import DiagnosticItem, SystemDoctor
from monika.core.security.credential_vault import vault
from monika.domain.ports.diagnostics_runtime_port import (
    AuthCliDiagnosticsSnapshot,
    DatabaseDiagnosticsResult,
    PriceIntegrityDiagnosticsResult,
    TerminalSdkProbeResult,
)


class _StubDiagPort:
    def __init__(self) -> None:
        self.sdk = TerminalSdkProbeResult(native_available=True, rpc_bridge_available=False, version="5.0")
        self.sdk_exc: Optional[Exception] = None
        self.auth = AuthCliDiagnosticsSnapshot(
            agy_binary="agy",
            agy_bridge_healthy=True,
            agy_bridge_tier="pro",
            opencode_oauth_configured=True,
            codex_oauth_configured=True,
        )
        self.auth_exc: Optional[Exception] = None
        self.offset: float = 2.0
        self.offset_exc: Optional[Exception] = None
        self.db_diag = DatabaseDiagnosticsResult(
            connected=True,
            backend_label="PostgreSQL",
            blocked_transactions=0,
            alembic_version="abc123",
        )
        self.db_exc: Optional[Exception] = None
        self.price_int = PriceIntegrityDiagnosticsResult(
            table_exists=True, canonical_column_exists=True, duplicate_groups=0
        )
        self.price_exc: Optional[Exception] = None
        self.dead_letters: int = 0
        self.dead_exc: Optional[Exception] = None

    def probe_broker_terminal_sdk(self) -> TerminalSdkProbeResult:
        if self.sdk_exc:
            raise self.sdk_exc
        return self.sdk

    def inspect_cli_auth_providers(self) -> AuthCliDiagnosticsSnapshot:
        if self.auth_exc:
            raise self.auth_exc
        return self.auth

    def get_configured_broker_offset_hours(self, settings) -> float:
        if self.offset_exc:
            raise self.offset_exc
        return self.offset

    async def probe_database_and_migrations(self) -> DatabaseDiagnosticsResult:
        if self.db_exc:
            raise self.db_exc
        return self.db_diag

    async def check_price_ohlcv_integrity(self) -> PriceIntegrityDiagnosticsResult:
        if self.price_exc:
            raise self.price_exc
        return self.price_int

    async def count_delivery_dead_letters(self) -> int:
        if self.dead_exc:
            raise self.dead_exc
        return self.dead_letters


@pytest.mark.asyncio
async def test_system_doctor_runtime_fs_deps_config_creds_mt5(monkeypatch: pytest.MonkeyPatch, tmp_path: Path) -> None:
    port = _StubDiagPort()
    monkeypatch.setattr("monika.application.bootstrap.resolve_port", lambda name, iface: port)

    doc = SystemDoctor(fix=False)
    data_dir = tmp_path / "data"
    data_dir.mkdir()
    vault_dir = data_dir / "vault"
    vault_dir.mkdir()
    pid_file = data_dir / "trading_agent.pid"
    pid_file.write_text("12345", encoding="utf-8")

    # 1. check_runtime_environment happy path + posix vault mode check
    monkeypatch.setattr("monika.core.paths.DATA_DIR", data_dir)
    monkeypatch.setattr("monika.core.native.rust_bridge.is_rust_accelerator_available", lambda: True)
    with monkeypatch.context() as mp:
        mp.setattr(os, "name", "posix")
        mp.setattr(Path, "stat", lambda self: SimpleNamespace(st_mode=0o777))
        doc.check_runtime_environment()

    # Happy Windows vault + old python version + bad pid + rust unavailable + vault stat error + missing data_dir
    doc2 = SystemDoctor(fix=True)
    monkeypatch.setattr("monika.core.native.rust_bridge.is_rust_accelerator_available", lambda: False)

    class _OldPy(tuple):
        major, minor, micro = 3, 10, 1

        def __new__(cls):
            return super().__new__(cls, (3, 10, 1))

    with monkeypatch.context() as mp:
        mp.setattr(sys, "version_info", _OldPy())
        pid_file.write_text("bad_pid", encoding="utf-8")
        doc2.check_runtime_environment()
        mp.setattr(Path, "stat", lambda self: (_ for _ in ()).throw(OSError("stat err")))
        doc2.check_runtime_environment()
        missing_data = tmp_path / "missing_data"
        monkeypatch.setattr("monika.core.paths.DATA_DIR", missing_data)
        doc2.check_runtime_environment()

    # 2. check_directories (missing fix=False, fix=True create success, fix=True makedirs error, exists)
    repo_root = tmp_path / "repo"
    repo_root.mkdir()
    monkeypatch.setattr("monika.core.paths.get_repo_root", lambda: repo_root)
    doc_nofix = SystemDoctor(fix=False)
    await doc_nofix.check_directories()
    assert any(d.status == "WARN" and d.fixable for d in doc_nofix.diagnostics)

    await doc2.check_directories()
    assert any(d.status == "FIXED" for d in doc2.diagnostics)
    await doc2.check_directories()  # Now all exist

    with monkeypatch.context() as mp:
        mp.setattr("monika.core.paths.get_repo_root", lambda: tmp_path / "repo_fail")
        mp.setattr(os, "makedirs", lambda *a, **k: (_ for _ in ()).throw(PermissionError("ro")))
        await doc2.check_directories()
        assert any(d.status == "FAIL" for d in doc2.diagnostics)

    # 3. check_dependencies across tiers & sdk probe variants
    with monkeypatch.context() as mp:
        mp.setattr(shutil, "which", lambda cmd: f"/bin/{cmd}")
        doc.check_dependencies({})
        mp.setattr(shutil, "which", lambda cmd: None)
        mp.setattr("monika.core.config.settings.get_installation_tier", lambda s: "trial")
        port.sdk = TerminalSdkProbeResult(native_available=False, rpc_bridge_available=True)
        doc.check_dependencies({})
        port.sdk = TerminalSdkProbeResult(native_available=False, rpc_bridge_available=False)
        doc.check_dependencies({})
        port.sdk = TerminalSdkProbeResult(native_available=False, rpc_bridge_available=False, error="sdk fail")
        doc.check_dependencies({})

        mp.setattr("monika.core.config.settings.get_installation_tier", lambda s: "full")
        doc.check_dependencies({})
        port.sdk = TerminalSdkProbeResult(native_available=False, rpc_bridge_available=False)
        doc.check_dependencies({})

    # 4. check_market_session + check_configuration
    with monkeypatch.context() as mp:
        mp.setattr("monika.application.validation.data_validator.is_forex_market_closed", lambda dt: True)
        doc.check_market_session()
        mp.setattr("monika.application.validation.data_validator.is_forex_market_closed", lambda dt: False)
        doc.check_market_session()

    with monkeypatch.context() as mp:
        for k in ("GUARDIAN_PORT", "DASHBOARD_PORT", "TIMESFM_SIDECAR_URL", "TIMESFM_PORT"):
            mp.delenv(k, raising=False)
        doc.check_configuration(
            {
                "paper_trading": {"enabled": True},
                "llm": {"task_roles": {"r": {}}},
                "guardian": {"port": 8001},
                "dashboard": {"port": 8000},
                "timesfm": {"sidecar_url": "http://127.0.0.1:8002"},
            }
        )
        doc.check_configuration(
            {
                "paper_trading": {},
                "llm": {},
                "guardian": SimpleNamespace(port=8002),
                "dashboard": {"port": 8000},
                "timesfm": {"sidecar_url": "http://127.0.0.1:8002"},
            }
        )
        doc.check_configuration(
            {
                "guardian": {"port": 8000},
                "dashboard": {"port": 8000},
                "timesfm": {"sidecar_url": "http://127.0.0.1:8002"},
            }
        )
        doc.check_configuration(
            {
                "guardian": {"port": 8001},
                "dashboard": {"port": 8002},
                "timesfm": {"sidecar_url": "http://127.0.0.1:8002"},
            }
        )
        bad_settings: Any = None
        doc.check_configuration(bad_settings)  # hits except Exception

    # 5. check_credentials across env keys, CLI auth variants, claude CLI, and all missing
    with monkeypatch.context() as mp:
        for k in (
            "GEMINI_API_KEY",
            "GEMINI_API_KEYS",
            "ANTHROPIC_API_KEY",
            "ANTHROPIC_API_KEYS",
            "OPENAI_API_KEY",
            "GROQ_API_KEY",
            "GROQ_API_KEYS",
            "DEEPSEEK_API_KEY",
            "OPENCODE_API_KEY",
            "CODEX_ACCESS_TOKEN",
            "OPENCODE_CLAUDE_PATH",
            "CLAUDE_CLI_PATH",
        ):
            mp.delenv(k, raising=False)
        mp.setenv("GEMINI_API_KEY", "k")
        mp.setattr(vault, "get_secret", lambda k: "sec" if k == "OPENCODE_API_KEY" else None)
        mp.setattr(shutil, "which", lambda cmd: "claude" if cmd == "claude" else None)
        fake_home = tmp_path / "home"
        (fake_home / ".claude").mkdir(parents=True)
        creds = fake_home / ".claude" / ".credentials.json"
        creds.write_text("{}", encoding="utf-8")
        mp.setattr(Path, "home", lambda: fake_home)
        mp.setattr(subprocess, "run", lambda *a, **k: SimpleNamespace(returncode=0, stdout="1.2.3\n"))
        doc.check_credentials({})

        # agy authenticated (not healthy), no credentials.json
        creds.unlink()
        port.auth = AuthCliDiagnosticsSnapshot(agy_binary="agy", agy_cli_authenticated=True, agy_cli_tier="free")
        doc.check_credentials({})
        mp.setattr(subprocess, "run", lambda *a, **k: SimpleNamespace(returncode=1, stdout=""))
        doc.check_credentials({})
        mp.setattr(subprocess, "run", lambda *a, **k: (_ for _ in ()).throw(OSError("sub fail")))
        doc.check_credentials({})

        # agy neither healthy nor auth, agy_binary None, active_count == 0
        mp.delenv("GEMINI_API_KEY", raising=False)
        mp.setattr(vault, "get_secret", lambda k: None)
        mp.setattr(shutil, "which", lambda cmd: None)
        port.auth = AuthCliDiagnosticsSnapshot(agy_binary="agy", agy_cli_message="logged out")
        doc.check_credentials({})
        port.auth = AuthCliDiagnosticsSnapshot(agy_binary=None)
        doc.check_credentials({})

        # inspect_cli_auth_providers raises -> LLM_PROVIDERS FAIL
        port.auth_exc = RuntimeError("auth down")
        doc.check_credentials({})
        port.auth_exc = None

    # 6. check_mt5 across path exists, paper, non-paper warn, offset ok/error
    with monkeypatch.context() as mp:
        for k in ("MT5_PATH", "MT5_ACCOUNT", "MT5_LOGIN"):
            mp.delenv(k, raising=False)
        mt5_exe = tmp_path / "terminal64.exe"
        mt5_exe.write_text("bin", encoding="utf-8")
        doc.check_mt5({"mt5": {"path": str(mt5_exe), "login": "123"}, "paper_trading": {"enabled": True}})
        doc.check_mt5({"paper_trading": {"enabled": True}})
        port.offset_exc = RuntimeError("no offset")
        doc.check_mt5({"paper_trading": {"enabled": False}, "mt5": {}})
        port.offset_exc = None


@pytest.mark.asyncio
async def test_doctor_db_probes_and_run_diagnostics_full_coverage(
    monkeypatch: pytest.MonkeyPatch, tmp_path: Path
) -> None:
    port = _StubDiagPort()
    monkeypatch.setattr("monika.application.bootstrap.resolve_port", lambda name, iface: port)

    doc_fix = SystemDoctor(fix=True, live_probes=False)
    doc_no = SystemDoctor(fix=False, live_probes=True)

    # 1. check_database_migrations
    port.db_diag = DatabaseDiagnosticsResult(connected=False, backend_label="PostgreSQL", error="")
    await doc_no.check_database_migrations()
    await doc_fix.check_database_migrations()

    port.db_diag = DatabaseDiagnosticsResult(
        connected=True, backend_label="PostgreSQL", blocked_transactions=2, alembic_table_missing=True
    )
    await doc_no.check_database_migrations()
    port.db_diag = DatabaseDiagnosticsResult(
        connected=True, backend_label="PostgreSQL", blocked_transactions=0, alembic_version="head1"
    )
    await doc_no.check_database_migrations()
    port.db_diag = DatabaseDiagnosticsResult(
        connected=True, backend_label="SQLite", blocked_transactions=None, alembic_version=None
    )
    await doc_no.check_database_migrations()

    port.db_exc = RuntimeError("db err")
    monkeypatch.setenv("DATABASE_URL", "sqlite:///a.db")
    await doc_no.check_database_migrations()
    await doc_fix.check_database_migrations()
    port.db_exc = None

    # 2. check_startup_checker_suite
    class _FakeCheckerOK:
        def __init__(self, settings, read_only):
            pass

        async def run_all_checks(self):
            return True, ["FAIL: bad", "WARN: warn", "plain notice"]

    monkeypatch.setattr("monika.application.agent.startup_checks.StartupChecker", _FakeCheckerOK)
    await doc_no.check_startup_checker_suite({})

    class _FakeCheckerFail:
        def __init__(self, settings, read_only):
            pass

        async def run_all_checks(self):
            return False, []

    monkeypatch.setattr("monika.application.agent.startup_checks.StartupChecker", _FakeCheckerFail)
    await doc_no.check_startup_checker_suite({})

    class _FakeCheckerErr:
        def __init__(self, settings, read_only):
            pass

        async def run_all_checks(self):
            raise RuntimeError("boom")

    monkeypatch.setattr("monika.application.agent.startup_checks.StartupChecker", _FakeCheckerErr)
    await doc_no.check_startup_checker_suite({})

    # 3. check_wal_integrity_and_repair
    good_wal = tmp_path / "sess.db"
    c = sqlite3.connect(str(good_wal))
    c.execute("CREATE TABLE t (x INT);")
    c.close()
    bad_wal = tmp_path / "corrupt.db"
    bad_wal.write_text("not sqlite", encoding="utf-8")
    err_wal = tmp_path / "err.db"
    err_wal.write_text("x", encoding="utf-8")
    miss_wal = tmp_path / "miss.db"

    monkeypatch.setattr("monika.core.paths.DATA_DIR", tmp_path)
    monkeypatch.setattr("monika.core.paths.get_session_db_path", lambda: good_wal)
    monkeypatch.setattr("monika.core.paths.get_checkpoints_db_path", lambda: bad_wal)
    monkeypatch.setattr("monika.core.paths.get_harness_state_db_path", lambda: miss_wal)
    doc_no.check_wal_integrity_and_repair()

    with monkeypatch.context() as mp:
        mp.setattr(
            sqlite3,
            "connect",
            lambda *a, **k: SimpleNamespace(
                cursor=lambda: SimpleNamespace(execute=lambda *_: None, fetchone=lambda: ("corrupt row",)),
                close=lambda: None,
            ),
        )
        doc_no.check_wal_integrity_and_repair()

    # 4. check_database_url_and_offline_integrity
    with monkeypatch.context() as mp:
        mp.delenv("DATABASE_URL", raising=False)
        doc_no.check_database_url_and_offline_integrity({"database": "not_dict"})
        doc_no.check_database_url_and_offline_integrity({"database": {"url": "mysql://localhost/db"}})

        # sqlite existing ok, sqlite PRAGMA non-ok, sqlite connect error, sqlite missing writable parent, sqlite missing unwritable parent, nt /C:/... branch
        monkeypatch.setattr("monika.core.paths.get_repo_root", lambda: tmp_path / "no_alembic")
        doc_no.check_database_url_and_offline_integrity({"database": {"url": f"sqlite:///{good_wal.as_posix()}"}})
        doc_no.check_database_url_and_offline_integrity({"database": {"url": f"sqlite:///{bad_wal.as_posix()}"}})

        rel_missing = tmp_path / "future.db"
        doc_no.check_database_url_and_offline_integrity({"database": {"url": f"sqlite:///{rel_missing.as_posix()}"}})
        doc_no.check_database_url_and_offline_integrity({"database": {"url": "sqlite://///missing_abs_xyz_123/x.db"}})
        doc_no.check_database_url_and_offline_integrity(
            {"database": {"url": "sqlite:///C:/missing_parent_xyz_123/x.db"}}
        )
        doc_no.check_database_url_and_offline_integrity({"database": {"url": "sqlite:///rel_parent_xyz_123/x.db"}})
        doc_no.check_database_url_and_offline_integrity({"database": {"url": "sqlite:rel_only.db"}})

        mp.setattr(
            sqlite3,
            "connect",
            lambda *a, **k: SimpleNamespace(
                cursor=lambda: SimpleNamespace(execute=lambda *_: None, fetchone=lambda: ("bad",)), close=lambda: None
            ),
        )
        doc_no.check_database_url_and_offline_integrity({"database": {"url": f"sqlite:///{good_wal.as_posix()}"}})

    # postgresql + alembic.ini present vs script error vs relative path
    monkeypatch.setenv("DATABASE_URL", "postgresql:///nodb")
    doc_no.check_database_url_and_offline_integrity({})
    repo_with_alembic = tmp_path / "alembic_repo"
    (repo_with_alembic / "alembic" / "versions").mkdir(parents=True)
    (repo_with_alembic / "alembic.ini").write_text("[alembic]\nscript_location = alembic\n", encoding="utf-8")
    monkeypatch.setenv("DATABASE_URL", "postgresql+asyncpg://localhost:5432/monika")
    monkeypatch.setattr("monika.core.paths.get_repo_root", lambda: repo_with_alembic)
    monkeypatch.setattr(
        "alembic.script.ScriptDirectory.from_config", lambda cfg: SimpleNamespace(get_current_head=lambda: "head_rev")
    )
    doc_no.check_database_url_and_offline_integrity({})
    monkeypatch.setattr(
        "alembic.script.ScriptDirectory.from_config", lambda cfg: (_ for _ in ()).throw(RuntimeError("alembic err"))
    )
    doc_no.check_database_url_and_offline_integrity({})

    # 5. check_redis (ok + error)
    class _FakeRedisClient:
        async def ping(self):
            return True

        async def aclose(self):
            return None

    import redis.asyncio as aioredis

    monkeypatch.setattr(aioredis, "from_url", lambda *a, **k: _FakeRedisClient())
    await doc_no.check_redis({})
    monkeypatch.setattr(
        aioredis,
        "from_url",
        lambda *a, **k: SimpleNamespace(
            ping=lambda: (_ for _ in ()).throw(ConnectionError("refused")), aclose=lambda: None
        ),
    )
    await doc_no.check_redis({})

    # 6. check_price_data_integrity (all 6 paths)
    for p_res in (
        PriceIntegrityDiagnosticsResult(False, False, error="err"),
        PriceIntegrityDiagnosticsResult(False, False),
        PriceIntegrityDiagnosticsResult(True, False),
        PriceIntegrityDiagnosticsResult(True, True, duplicate_groups=0),
        PriceIntegrityDiagnosticsResult(True, True, duplicate_groups=4),
    ):
        port.price_int = p_res
        await doc_no.check_price_data_integrity()
    port.price_exc = RuntimeError("price err")
    await doc_no.check_price_data_integrity()
    port.price_exc = None

    # 7. check_delivery_dead_letters
    port.dead_letters = 3
    await doc_no.check_delivery_dead_letters()
    port.dead_letters = 0
    await doc_no.check_delivery_dead_letters()
    port.dead_exc = RuntimeError("dl err")
    await doc_no.check_delivery_dead_letters()
    port.dead_exc = None

    # 8. run_diagnostics full orchestration (live_probes=True + load_all_config ok, AND live_probes=False + load_all_config error)
    monkeypatch.setattr("monika.core.config.settings.load_all_config", lambda: {"paper_trading": {"enabled": True}})
    items_live = await SystemDoctor(fix=False, live_probes=True).run_diagnostics()
    assert len(items_live) > 5 and isinstance(items_live[0], DiagnosticItem)

    monkeypatch.setattr(
        "monika.core.config.settings.load_all_config", lambda: (_ for _ in ()).throw(RuntimeError("cfg err"))
    )
    items_off = await SystemDoctor(fix=False, live_probes=False).run_diagnostics()
    assert any(i.name == "load_all_config" and i.status == "FAIL" for i in items_off)
