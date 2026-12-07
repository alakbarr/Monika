# ==============================================================================
# File: tests/unit/interfaces/cli/test_phase4b2_wizard.py
# Description: 100% stmt+branch coverage tests for cli/wizard/
# ==============================================================================

from __future__ import annotations

import builtins
import io
import os
import sys
import types
from pathlib import Path
from types import SimpleNamespace
from typing import Any

import pytest

from monika.interfaces.cli.wizard import SetupWizard, clean_terminal_input
from monika.interfaces.cli.wizard import probes, runner, steps_broker_db, steps_llm_risk, steps_paper_telegram


@pytest.fixture(autouse=True)
def _isolate_env(monkeypatch: pytest.MonkeyPatch) -> None:
    keys_to_clear = {
        "MT5_ACCOUNT",
        "MT5_PASSWORD",
        "MT5_SERVER",
        "MT5_PATH",
        "MT5_LINUX_HOST",
        "MT5_LINUX_PORT",
        "DATABASE_URL",
        "GEMINI_API_KEY",
        "GEMINI_API_KEYS",
        "GEMINI_PAID_API_KEY",
        "OPENROUTER_API_KEY",
        "OPENROUTER_PAID_API_KEY",
        "GROQ_API_KEY",
        "GROQ_API_KEYS",
        "ANTHROPIC_API_KEY",
        "OPENAI_API_KEY",
        "DEEPSEEK_API_KEY",
        "TYPESAFE_API_KEY",
        "TYPESAFE_API_KEYS",
        "MISTRAL_API_KEY",
        "TELEGRAM_BOT_TOKEN",
        "TELEGRAM_ADMIN_CHAT_ID",
    }
    try:
        from monika.core.models.store import ModelCatalogStore

        for prov in ModelCatalogStore.get_instance().get_snapshot().provider_index.values():
            if prov.api_key_env:
                keys_to_clear.add(prov.api_key_env)
            keys_to_clear.update(k for k in prov.fallback_api_key_envs if k)
    except OSError, ValueError, RuntimeError:
        pass
    for key in keys_to_clear:
        monkeypatch.delenv(key, raising=False)


# ---------------------------------------------------------------------------
# probes.py
# ---------------------------------------------------------------------------


def test_probes_clean_and_missing_items(monkeypatch: pytest.MonkeyPatch) -> None:
    assert clean_terminal_input("") == ""
    assert clean_terminal_input("\x1b[200~  abc \x1b[201~") == "abc"

    missing = probes.get_missing_setup_items()
    assert missing == {"mt5": True, "db": True, "llm": True}

    monkeypatch.setenv("MT5_ACCOUNT", "123")
    monkeypatch.setenv("MT5_PASSWORD", "pw")
    monkeypatch.setenv("DATABASE_URL", "sqlite:///x.db")
    monkeypatch.setenv("GROQ_API_KEY", "gsk_123")
    assert probes.get_missing_setup_items() == {"mt5": False, "db": False, "llm": False}


def test_probes_detect_mt5_path(monkeypatch: pytest.MonkeyPatch, tmp_path: Path) -> None:
    real_exists = os.path.exists
    # Non-win32: found vs not found
    monkeypatch.setattr(sys, "platform", "linux")
    monkeypatch.setattr(os.path, "exists", lambda p: p == "/opt/mt5/terminal64.exe")
    assert probes.detect_mt5_path() == "/opt/mt5/terminal64.exe"
    monkeypatch.setattr(os.path, "exists", lambda p: False)
    assert probes.detect_mt5_path() is None

    # Win32: direct candidate hit
    monkeypatch.setattr(sys, "platform", "win32")
    monkeypatch.setattr(os.path, "exists", lambda p: p == r"C:\Program Files\MetaTrader 5\terminal64.exe")
    assert probes.detect_mt5_path() == r"C:\Program Files\MetaTrader 5\terminal64.exe"

    # Win32: scan_dirs with Programs subdir, non-dir, PermissionError, hit & miss
    pf = tmp_path / "ProgramFiles"
    progs = pf / "Programs"
    broker_dir = progs / "BrokerMT5"
    broker_dir.mkdir(parents=True)
    exe = broker_dir / "terminal64.exe"
    exe.write_text("x", encoding="utf-8")
    (pf / "regular.txt").write_text("x", encoding="utf-8")
    empty_dir = pf / "EmptyDir"
    empty_dir.mkdir()
    err_dir = tmp_path / "Unreadable"
    err_dir.mkdir()

    monkeypatch.setenv("ProgramFiles", str(pf))
    monkeypatch.setenv("ProgramFiles(x86)", str(err_dir))
    monkeypatch.delenv("ProgramW6432", raising=False)
    monkeypatch.delenv("LOCALAPPDATA", raising=False)

    orig_listdir = os.listdir
    monkeypatch.setattr(
        os.path,
        "exists",
        lambda p: False if str(p).startswith("C:\\Program Files") else real_exists(p),
    )

    def fake_listdir(path: str) -> list[str]:
        if path == str(err_dir):
            raise PermissionError("denied")
        return orig_listdir(path)

    monkeypatch.setattr(os, "listdir", fake_listdir)
    assert probes.detect_mt5_path() == str(exe)

    # Miss after scanning
    exe.unlink()
    assert probes.detect_mt5_path() is None


def test_probes_detect_9router_status(monkeypatch: pytest.MonkeyPatch) -> None:
    import shutil
    import urllib.request

    monkeypatch.setattr(shutil, "which", lambda name: f"/bin/{name}" if name in ("node", "npx") else None)

    class _Resp:
        def __init__(self, status: int) -> None:
            self.status = status

        def __enter__(self) -> _Resp:
            return self

        def __exit__(self, *args: Any) -> None:
            return None

    monkeypatch.setattr(urllib.request, "urlopen", lambda req, timeout=0.8: _Resp(200))
    st = probes.detect_9router_status()
    assert st == {"node": True, "npx": True, "router_installed": True, "running": True}

    monkeypatch.setattr(urllib.request, "urlopen", lambda req, timeout=0.8: _Resp(503))
    assert probes.detect_9router_status()["running"] is False

    def boom(*args: Any, **kwargs: Any) -> None:
        raise OSError("conn refused")

    monkeypatch.setattr(urllib.request, "urlopen", boom)
    assert probes.detect_9router_status()["running"] is False


def test_probes_test_mt5_connection(monkeypatch: pytest.MonkeyPatch) -> None:
    from monika.application.services.onboarding_service import OnboardingService

    for stage in ("import", "initialize", "login", "other"):
        monkeypatch.setattr(
            OnboardingService,
            "probe_mt5_connection",
            staticmethod(lambda a, p, s, path, st=stage: {"ok": False, "stage": st, "error": "err"}),
        )
        assert probes.test_mt5_connection("1", "pw", "Srv", "") is False

    monkeypatch.setattr(
        OnboardingService,
        "probe_mt5_connection",
        staticmethod(
            lambda a, p, s, path: {
                "ok": True,
                "company": "MQ",
                "server": "Demo",
                "login": 1,
                "balance": 1000,
                "currency": "USD",
                "leverage": 100,
                "trade_allowed": False,
                "probe_symbol": None,
            }
        ),
    )
    assert probes.test_mt5_connection("1", "pw", "Srv", "") is True

    monkeypatch.setattr(
        OnboardingService,
        "probe_mt5_connection",
        staticmethod(
            lambda a, p, s, path: {
                "ok": True,
                "company": "MQ",
                "login": 1,
                "balance": 500,
                "trade_allowed": True,
                "probe_symbol": "EURUSD",
                "probe_spread": 10,
            }
        ),
    )
    assert probes.test_mt5_connection("1", "pw", "Srv", "") is True


@pytest.mark.asyncio
async def test_probes_test_db_connection_async_loop(monkeypatch: pytest.MonkeyPatch) -> None:
    from monika.application.services.onboarding_service import OnboardingService

    async def ok_ping(url: str) -> None:
        return None

    monkeypatch.setattr(OnboardingService, "test_database_connectivity", staticmethod(ok_ping))
    assert probes.test_db_connection("sqlite+aiosqlite:///x.db") is True


def test_probes_test_db_connection_sync_and_errors(monkeypatch: pytest.MonkeyPatch) -> None:
    from monika.application.services.onboarding_service import OnboardingService

    async def ok_ping(url: str) -> None:
        return None

    async def fail_ping(url: str) -> str:
        return "bad dsn"

    async def err_ping(url: str) -> None:
        raise RuntimeError("boom")

    monkeypatch.setattr(OnboardingService, "test_database_connectivity", staticmethod(ok_ping))
    assert probes.test_db_connection("sqlite:///ok") is True

    monkeypatch.setattr(OnboardingService, "test_database_connectivity", staticmethod(fail_ping))
    assert probes.test_db_connection("sqlite:///fail") is False

    monkeypatch.setattr(OnboardingService, "test_database_connectivity", staticmethod(err_ping))
    assert probes.test_db_connection("sqlite:///err") is False


def test_probes_test_llm_connection(monkeypatch: pytest.MonkeyPatch) -> None:
    import importlib

    fake_genai = types.ModuleType("google.genai")

    class _FakeGenaiClient:
        def __init__(self, api_key: str) -> None:
            self.models = SimpleNamespace(generate_content=lambda **kw: None)

    setattr(fake_genai, "Client", _FakeGenaiClient)
    orig_import = importlib.import_module
    monkeypatch.setattr(
        importlib,
        "import_module",
        lambda name: fake_genai if name == "google.genai" else orig_import(name),
    )
    assert probes.test_llm_connection("gemini", "k") is True

    fake_anth = types.ModuleType("anthropic")

    class _FakeAnth:
        def __init__(self, api_key: str) -> None:
            self.messages = SimpleNamespace(create=lambda **kw: None)

    setattr(fake_anth, "Anthropic", _FakeAnth)
    monkeypatch.setitem(sys.modules, "anthropic", fake_anth)
    assert probes.test_llm_connection("anthropic", "k") is True

    fake_openai = types.ModuleType("openai")

    class _FakeOpenAI:
        def __init__(self, api_key: str, base_url: Any = None) -> None:
            self.chat = SimpleNamespace(completions=SimpleNamespace(create=lambda **kw: None))

    setattr(fake_openai, "OpenAI", _FakeOpenAI)
    monkeypatch.setitem(sys.modules, "openai", fake_openai)
    assert probes.test_llm_connection("openai", "k") is True
    assert probes.test_llm_connection("groq", "k") is True

    # Unsupported & None provider
    assert probes.test_llm_connection("unknown", "k") is False
    assert probes.test_llm_connection("", "k") is False

    # Exception path
    def bad_import(name: str) -> Any:
        raise ImportError("missing sdk")

    monkeypatch.setattr(importlib, "import_module", bad_import)
    assert probes.test_llm_connection("gemini", "k") is False


# ---------------------------------------------------------------------------
# steps_broker_db.py
# ---------------------------------------------------------------------------


def test_step_broker_all_paths(monkeypatch: pytest.MonkeyPatch, tmp_path: Path) -> None:
    # Skipped section
    assert steps_broker_db.step_broker(
        section="db", current_step=1, env_updates={}, settings_updates={}, ask_step=lambda *a, **k: ""
    ) == (2, True)

    # Linux choices 1 and 3
    monkeypatch.setattr(sys, "platform", "linux")
    su1: dict[str, Any] = {}
    assert steps_broker_db.step_broker(
        section="all", current_step=1, env_updates={}, settings_updates=su1, ask_step=lambda *a, **k: "1"
    ) == (2, True)
    assert su1["execution"]["adapter_type"] == "mock"

    ans3 = iter(["3", "http://gw:8080"])
    su3: dict[str, Any] = {}
    assert steps_broker_db.step_broker(
        section="all", current_step=1, env_updates={}, settings_updates=su3, ask_step=lambda *a, **k: next(ans3)
    ) == (2, True)
    assert su3["execution"]["remote_gateway_url"] == "http://gw:8080"

    # Linux choice 2 -> falls through to detect_mt5_path; skip in detect loop
    ans2 = iter(["2", "10.0.0.1", "18812", "b", "r", "unknown_cmd", "s"])
    monkeypatch.setattr(steps_broker_db, "detect_mt5_path", lambda: None)
    eu2: dict[str, str] = {}
    su2: dict[str, Any] = {}
    assert steps_broker_db.step_broker(
        section="all", current_step=1, env_updates=eu2, settings_updates=su2, ask_step=lambda *a, **k: next(ans2)
    ) == (2, True)
    assert eu2["MT5_LINUX_HOST"] == "10.0.0.1"

    # Win32: retry detect -> found, then account skip
    monkeypatch.setattr(sys, "platform", "win32")
    detect_seq = iter([None, "C:/MT5/terminal64.exe"])
    monkeypatch.setattr(steps_broker_db, "detect_mt5_path", lambda: next(detect_seq))
    ans_skip_acc = iter(["r", "b", "s"])
    assert steps_broker_db.step_broker(
        section="mt5", current_step=1, env_updates={}, settings_updates={}, ask_step=lambda *a, **k: next(ans_skip_acc)
    ) == (2, True)

    # Win32: custom path exists, empty account & password & server (skips env/confirm)
    custom_exe = tmp_path / "terminal64.exe"
    custom_exe.write_text("x", encoding="utf-8")
    monkeypatch.setattr(steps_broker_db, "detect_mt5_path", lambda: None)
    ans_custom = iter([str(custom_exe), "", "b", "", "b", ""])
    eu_custom: dict[str, str] = {}
    assert steps_broker_db.step_broker(
        section="mt5",
        current_step=1,
        env_updates=eu_custom,
        settings_updates={},
        ask_step=lambda *a, **k: next(ans_custom),
    ) == (2, True)
    assert eu_custom["MT5_PATH"] == str(custom_exe)

    # Win32: detected immediately, full creds + Confirm True vs Confirm False
    monkeypatch.setattr(steps_broker_db, "detect_mt5_path", lambda: "C:/mt5.exe")
    tested: list[str] = []
    monkeypatch.setattr(steps_broker_db, "test_mt5_connection", lambda *a: tested.append("yes") or True)
    monkeypatch.setattr(steps_broker_db.Confirm, "ask", staticmethod(lambda *a, **k: True))
    ans_full = iter(["1001", "secret", "Srv"])
    eu_full: dict[str, str] = {}
    assert steps_broker_db.step_broker(
        section="mt5", current_step=1, env_updates=eu_full, settings_updates={}, ask_step=lambda *a, **k: next(ans_full)
    ) == (2, True)
    assert tested == ["yes"]

    monkeypatch.setattr(steps_broker_db.Confirm, "ask", staticmethod(lambda *a, **k: False))
    ans_noconf = iter(["1001", "secret", "Srv"])
    assert steps_broker_db.step_broker(
        section="mt5", current_step=1, env_updates={}, settings_updates={}, ask_step=lambda *a, **k: next(ans_noconf)
    ) == (2, True)


def test_step_db_all_paths(monkeypatch: pytest.MonkeyPatch) -> None:
    import subprocess
    import time

    assert steps_broker_db.step_db(
        section="mt5", installed_tier="full", current_step=2, env_updates={}, ask_step=lambda *a, **k: ""
    ) == (3, True)

    # Trial skips choices
    eu_trial: dict[str, str] = {}
    assert steps_broker_db.step_db(
        section="all", installed_tier="trial", current_step=2, env_updates=eu_trial, ask_step=lambda *a, **k: ""
    ) == (3, True)
    assert "sqlite" in eu_trial["DATABASE_URL"]

    # Back at choice & back at URL
    assert steps_broker_db.step_db(
        section="db", installed_tier="full", current_step=2, env_updates={}, ask_step=lambda *a, **k: "b"
    ) == (1, True)
    ans_back_url = iter(["2", "back"])
    assert steps_broker_db.step_db(
        section="db", installed_tier="full", current_step=2, env_updates={}, ask_step=lambda *a, **k: next(ans_back_url)
    ) == (1, True)

    # Empty db_url
    ans_empty = iter(["2", ""])
    assert steps_broker_db.step_db(
        section="db", installed_tier="full", current_step=2, env_updates={}, ask_step=lambda *a, **k: next(ans_empty)
    ) == (3, True)

    # SQLite in full tier, Confirm migrate False
    monkeypatch.setattr(steps_broker_db.Confirm, "ask", staticmethod(lambda *a, **k: False))
    assert steps_broker_db.step_db(
        section="db", installed_tier="full", current_step=2, env_updates={}, ask_step=lambda *a, **k: "1"
    ) == (3, True)

    # Postgres: test fails -> Docker succeeds -> Alembic succeeds
    monkeypatch.setattr(steps_broker_db, "test_db_connection", lambda url: False)
    monkeypatch.setattr(time, "sleep", lambda s: None)
    monkeypatch.setattr(steps_broker_db.Confirm, "ask", staticmethod(lambda *a, **k: True))
    monkeypatch.setattr(
        subprocess,
        "run",
        lambda *a, **k: SimpleNamespace(returncode=0, stderr="", stdout=""),
    )
    ans_pg = iter(["2", "postgresql+asyncpg://u:p@h/db"])
    eu_pg: dict[str, str] = {}
    assert steps_broker_db.step_db(
        section="db", installed_tier="full", current_step=2, env_updates=eu_pg, ask_step=lambda *a, **k: next(ans_pg)
    ) == (3, True)
    assert "monika_trading" in eu_pg["DATABASE_URL"]

    # Postgres: test fails -> Docker non-zero & Alembic non-zero
    monkeypatch.setattr(
        subprocess,
        "run",
        lambda *a, **k: SimpleNamespace(returncode=1, stderr="err", stdout=""),
    )
    ans_pg_fail = iter(["2", "postgresql+asyncpg://u:p@h/db"])
    assert steps_broker_db.step_db(
        section="db", installed_tier="full", current_step=2, env_updates={}, ask_step=lambda *a, **k: next(ans_pg_fail)
    ) == (3, True)

    # Postgres: Docker raises & Alembic raises
    def sub_boom(*a: Any, **k: Any) -> Any:
        raise OSError("no binary")

    monkeypatch.setattr(subprocess, "run", sub_boom)
    ans_pg_exc = iter(["2", "postgresql+asyncpg://u:p@h/db"])
    assert steps_broker_db.step_db(
        section="db", installed_tier="full", current_step=2, env_updates={}, ask_step=lambda *a, **k: next(ans_pg_exc)
    ) == (3, True)

    # Postgres: test fails -> Docker Confirm False, Alembic Confirm False
    conf_seq = iter([True, False, False])
    monkeypatch.setattr(steps_broker_db.Confirm, "ask", staticmethod(lambda *a, **k: next(conf_seq)))
    ans_pg_nodock = iter(["2", "postgresql+asyncpg://u:p@h/db"])
    assert steps_broker_db.step_db(
        section="db",
        installed_tier="full",
        current_step=2,
        env_updates={},
        ask_step=lambda *a, **k: next(ans_pg_nodock),
    ) == (3, True)


# ---------------------------------------------------------------------------
# steps_llm_risk.py
# ---------------------------------------------------------------------------


def test_step_llm_all_paths(monkeypatch: pytest.MonkeyPatch) -> None:
    from monika.core.config.profile_applicator import ProfileApplicator

    assert steps_llm_risk.step_llm(
        section="db",
        installed_tier="trial",
        current_step=3,
        env_updates={},
        settings_updates={},
        ask_step=lambda *a, **k: "",
    ) == (4, True)

    # Back at gemini prompt
    assert steps_llm_risk.step_llm(
        section="llm",
        installed_tier="trial",
        current_step=3,
        env_updates={},
        settings_updates={},
        ask_step=lambda *a, **k: "b",
    ) == (2, True)

    # Back at openrouter / groq / anthropic / openai
    for seq in (["", "b"], ["", "o", "b"], ["", "o", "g", "b"], ["", "o", "g", "a", "b"]):
        it = iter(seq)
        assert steps_llm_risk.step_llm(
            section="llm",
            installed_tier="trial",
            current_step=3,
            env_updates={},
            settings_updates={},
            ask_step=lambda *a, **k: next(it),
        ) == (2, True)

    # No key at all -> returns current_step (retry)
    it_none = iter(["", "", "", "", ""])
    assert steps_llm_risk.step_llm(
        section="llm",
        installed_tier="trial",
        current_step=3,
        env_updates={},
        settings_updates={},
        ask_step=lambda *a, **k: next(it_none),
    ) == (3, True)

    # Single gemini key -> add 2nd (empty) + skip test + trial more=False + 9router running + profile 7 (keep)
    monkeypatch.setattr(steps_llm_risk.Confirm, "ask", staticmethod(lambda msg, default=False: "2nd" in msg))
    monkeypatch.setattr(steps_llm_risk, "detect_9router_status", lambda: {"running": True, "router_installed": True})
    it1 = iter(["gem1", "", "7"])
    su1: dict[str, Any] = {}
    assert steps_llm_risk.step_llm(
        section="llm",
        installed_tier="trial",
        current_step=3,
        env_updates={},
        settings_updates=su1,
        ask_step=lambda *a, **k: next(it1),
    ) == (4, True)
    assert su1["llm"]["nine_router"]["enabled"] is True

    # Single gemini key -> add 2nd + add 3rd (empty), skip test, 9router not installed, profile 6
    conf_seq2 = iter([True, True, False, False])
    monkeypatch.setattr(steps_llm_risk.Confirm, "ask", staticmethod(lambda *a, **k: next(conf_seq2)))
    monkeypatch.setattr(steps_llm_risk, "detect_9router_status", lambda: {"running": False, "router_installed": False})
    monkeypatch.setattr(ProfileApplicator, "detect_available_providers", staticmethod(lambda e: ["gemini"]))
    monkeypatch.setattr(ProfileApplicator, "build_task_roles_config", staticmethod(lambda p, d: {"role": "m"}))
    it2 = iter(["gem1", "gem2", "", "6"])
    su2: dict[str, Any] = {}
    assert steps_llm_risk.step_llm(
        section="llm",
        installed_tier="trial",
        current_step=3,
        env_updates={},
        settings_updates=su2,
        ask_step=lambda *a, **k: next(it2),
    ) == (4, True)
    assert su2["llm"]["active_profile"] == "low_latency_cheap"

    # Full tier: 1 key + 2nd + 3rd, test gemini (mix True/False), alt providers tested (True & False), 9router installed enabled=True/False
    conf_seq3 = iter([True] * 7)
    monkeypatch.setattr(steps_llm_risk.Confirm, "ask", staticmethod(lambda *a, **k: next(conf_seq3)))
    llm_results = iter([True, False, True, True, True, True])
    monkeypatch.setattr(steps_llm_risk, "test_llm_connection", lambda p, k: next(llm_results))
    monkeypatch.setattr(steps_llm_risk, "detect_9router_status", lambda: {"running": False, "router_installed": True})
    it3 = iter(["gem1", "gem2", "gem3", "or_k", "gq_k", "an_k", "oa_k", "5"])
    eu3: dict[str, str] = {}
    su3: dict[str, Any] = {}
    assert steps_llm_risk.step_llm(
        section="llm",
        installed_tier="full",
        current_step=3,
        env_updates=eu3,
        settings_updates=su3,
        ask_step=lambda *a, **k: next(it3),
    ) == (4, True)
    assert eu3["OPENROUTER_API_KEY"] == "or_k"
    assert su3["llm"]["nine_router"]["enabled"] is True

    # Multiple comma-separated gemini keys, test False, alt providers test Confirm False, 9router Confirm False
    monkeypatch.setattr(steps_llm_risk.Confirm, "ask", staticmethod(lambda *a, **k: False))
    it4 = iter(["g1,g2", "or", "gq", "an", "oa", "7"])
    assert steps_llm_risk.step_llm(
        section="llm",
        installed_tier="full",
        current_step=3,
        env_updates={},
        settings_updates={},
        ask_step=lambda *a, **k: next(it4),
    ) == (4, True)

    # Single key with 2nd=False (69->78), and 2nd=True with 3rd=False (73->78)
    monkeypatch.setattr(steps_llm_risk.Confirm, "ask", staticmethod(lambda *a, **k: False))
    it5 = iter(["gem1", "7"])
    assert steps_llm_risk.step_llm(
        section="llm",
        installed_tier="trial",
        current_step=3,
        env_updates={},
        settings_updates={},
        ask_step=lambda *a, **k: next(it5),
    ) == (4, True)

    conf_seq6 = iter([True, False, False, False, False])
    monkeypatch.setattr(steps_llm_risk.Confirm, "ask", staticmethod(lambda *a, **k: next(conf_seq6)))
    it6 = iter(["gem1", "gem2", "7"])
    assert steps_llm_risk.step_llm(
        section="llm",
        installed_tier="trial",
        current_step=3,
        env_updates={},
        settings_updates={},
        ask_step=lambda *a, **k: next(it6),
    ) == (4, True)


def test_step_risk_all_paths() -> None:
    assert steps_llm_risk.step_risk(section="db", current_step=4, settings_updates={}, ask_step=lambda *a, **k: "") == (
        5,
        True,
    )
    assert steps_llm_risk.step_risk(
        section="risk", current_step=4, settings_updates={}, ask_step=lambda *a, **k: "b"
    ) == (3, True)

    su: dict[str, Any] = {}
    # SSOT profile when trading.risk not dict yet
    assert steps_llm_risk.step_risk(
        section="risk", current_step=4, settings_updates=su, ask_step=lambda *a, **k: "1"
    ) == (5, True)
    # SSOT profile when trading.risk is already a dict
    assert steps_llm_risk.step_risk(
        section="risk", current_step=4, settings_updates=su, ask_step=lambda *a, **k: "1"
    ) == (5, True)

    # Custom parameters (valid & invalid fallback)
    it_custom = iter(["99", "2.5", "4.0", "5"])
    su_c: dict[str, Any] = {}
    assert steps_llm_risk.step_risk(
        section="risk", current_step=4, settings_updates=su_c, ask_step=lambda *a, **k: next(it_custom)
    ) == (5, True)
    assert su_c["trading"]["risk"]["risk_percent_per_trade"] == 2.5

    it_bad = iter(["abc", "bad", "bad", "bad"])
    su_bad: dict[str, Any] = {}
    assert steps_llm_risk.step_risk(
        section="risk", current_step=4, settings_updates=su_bad, ask_step=lambda *a, **k: next(it_bad)
    ) == (5, True)
    assert su_bad["trading"]["risk"]["risk_percent_per_trade"] == 1.0


# ---------------------------------------------------------------------------
# steps_paper_telegram.py
# ---------------------------------------------------------------------------


def test_step_paper_all_paths(monkeypatch: pytest.MonkeyPatch) -> None:
    from monika.application.services.cli_runtime_service import CliRuntimeService

    assert steps_paper_telegram.step_paper(
        section="db", current_step=5, settings_updates={}, ask_step=lambda *a, **k: ""
    ) == (6, True)
    assert steps_paper_telegram.step_paper(
        section="paper", current_step=5, settings_updates={}, ask_step=lambda *a, **k: "b"
    ) == (4, True)

    # Back at min_trades and back at min_wr
    it_b1 = iter(["y", "b"])
    assert steps_paper_telegram.step_paper(
        section="paper", current_step=5, settings_updates={}, ask_step=lambda *a, **k: next(it_b1)
    ) == (4, True)
    it_b2 = iter(["y", "50", "b"])
    assert steps_paper_telegram.step_paper(
        section="paper", current_step=5, settings_updates={}, ask_step=lambda *a, **k: next(it_b2)
    ) == (4, True)

    # Live mode: grad fails -> force_override=True, clamp min_trades, bad min_wr, out-of-range min_wr, low min_wr
    async def grad_fail(su: Any) -> tuple[bool, str]:
        return False, "not enough"

    monkeypatch.setattr(CliRuntimeService, "check_paper_graduation", staticmethod(grad_fail))
    monkeypatch.setattr(steps_paper_telegram.Confirm, "ask", staticmethod(lambda *a, **k: True))
    it_clamp = iter(["n", "5", "bad"])
    su_c: dict[str, Any] = {}
    assert steps_paper_telegram.step_paper(
        section="paper", current_step=5, settings_updates=su_c, ask_step=lambda *a, **k: next(it_clamp)
    ) == (6, True)
    assert su_c["paper_trading"]["enabled"] is True

    # force_override=False with short reason -> stays paper; out-of-range wr (200) -> default
    monkeypatch.setattr(steps_paper_telegram.Confirm, "ask", staticmethod(lambda *a, **k: False))
    it_short = iter(["n", "no", "abc", "200"])
    su_s: dict[str, Any] = {}
    assert steps_paper_telegram.step_paper(
        section="paper", current_step=5, settings_updates=su_s, ask_step=lambda *a, **k: next(it_short)
    ) == (6, True)
    assert su_s["paper_trading"]["enabled"] is True

    # force_override=False with valid >=5 char reason & low win rate (<55)
    it_ovr = iter(["n", "valid audit reason", "60", "30"])
    su_o: dict[str, Any] = {}
    assert steps_paper_telegram.step_paper(
        section="paper", current_step=5, settings_updates=su_o, ask_step=lambda *a, **k: next(it_ovr)
    ) == (6, True)
    assert su_o["paper_trading"]["enabled"] is False

    # grad passes + non-digit min_trades
    async def grad_pass(su: Any) -> tuple[bool, str]:
        return True, "ok"

    monkeypatch.setattr(CliRuntimeService, "check_paper_graduation", staticmethod(grad_pass))
    it_pass = iter(["n", "notint", "60"])
    assert steps_paper_telegram.step_paper(
        section="paper", current_step=5, settings_updates={}, ask_step=lambda *a, **k: next(it_pass)
    ) == (6, True)

    # grad raises exception
    async def grad_boom(su: Any) -> tuple[bool, str]:
        raise RuntimeError("db err")

    monkeypatch.setattr(CliRuntimeService, "check_paper_graduation", staticmethod(grad_boom))
    monkeypatch.setattr(steps_paper_telegram.Confirm, "ask", staticmethod(lambda *a, **k: True))
    it_boom = iter(["n", "50", "55"])
    assert steps_paper_telegram.step_paper(
        section="paper", current_step=5, settings_updates={}, ask_step=lambda *a, **k: next(it_boom)
    ) == (6, True)


@pytest.mark.asyncio
async def test_step_paper_inside_running_loop(monkeypatch: pytest.MonkeyPatch) -> None:
    from monika.application.services.cli_runtime_service import CliRuntimeService

    async def grad_pass(su: Any) -> tuple[bool, str]:
        return True, "ok"

    monkeypatch.setattr(CliRuntimeService, "check_paper_graduation", staticmethod(grad_pass))
    it = iter(["n", "60", "60"])
    assert steps_paper_telegram.step_paper(
        section="paper", current_step=5, settings_updates={}, ask_step=lambda *a, **k: next(it)
    ) == (6, True)


def test_step_telegram_all_paths(monkeypatch: pytest.MonkeyPatch) -> None:
    import urllib.request

    assert steps_paper_telegram.step_telegram(
        section="db",
        installed_tier="trial",
        current_step=6,
        env_updates={},
        settings_updates={},
        ask_step=lambda *a, **k: "",
    ) == (7, True)

    # Trial skipped at confirm
    monkeypatch.setattr(steps_paper_telegram.Confirm, "ask", staticmethod(lambda *a, **k: False))
    assert steps_paper_telegram.step_telegram(
        section="all",
        installed_tier="trial",
        current_step=6,
        env_updates={},
        settings_updates={},
        ask_step=lambda *a, **k: "",
    ) == (7, True)

    # Trial confirm True -> skip at token prompt & back at token prompt
    monkeypatch.setattr(steps_paper_telegram.Confirm, "ask", staticmethod(lambda *a, **k: True))
    assert steps_paper_telegram.step_telegram(
        section="telegram",
        installed_tier="trial",
        current_step=6,
        env_updates={},
        settings_updates={},
        ask_step=lambda *a, **k: "s",
    ) == (7, True)
    assert steps_paper_telegram.step_telegram(
        section="telegram",
        installed_tier="trial",
        current_step=6,
        env_updates={},
        settings_updates={},
        ask_step=lambda *a, **k: "b",
    ) == (5, True)

    # Full tier: empty token -> valid token, empty chat_id -> back
    it_back_chat = iter(["", "tok1", "", "b"])
    assert steps_paper_telegram.step_telegram(
        section="telegram",
        installed_tier="full",
        current_step=6,
        env_updates={},
        settings_updates={},
        ask_step=lambda *a, **k: next(it_back_chat),
    ) == (5, True)

    # Back at voice prompt
    it_back_voice = iter(["tok1", "123", "b"])
    assert steps_paper_telegram.step_telegram(
        section="telegram",
        installed_tier="full",
        current_step=6,
        env_updates={},
        settings_updates={},
        ask_step=lambda *a, **k: next(it_back_voice),
    ) == (5, True)

    # Success greeting (200), non-200 greeting, exception greeting, Confirm False greeting
    class _Resp:
        def __init__(self, status: int) -> None:
            self.status = status

        def __enter__(self) -> _Resp:
            return self

        def __exit__(self, *args: Any) -> None:
            return None

    monkeypatch.setattr(urllib.request, "urlopen", lambda req, timeout=5: _Resp(200))
    it_ok = iter(["tok1", "123", "y"])
    eu: dict[str, str] = {}
    su: dict[str, Any] = {}
    assert steps_paper_telegram.step_telegram(
        section="telegram",
        installed_tier="full",
        current_step=6,
        env_updates=eu,
        settings_updates=su,
        ask_step=lambda *a, **k: next(it_ok),
    ) == (7, True)
    assert eu["TELEGRAM_BOT_TOKEN"] == "tok1"
    assert su["telegram"]["voice_enabled"] is True

    monkeypatch.setattr(urllib.request, "urlopen", lambda req, timeout=5: _Resp(500))
    it_500 = iter(["tok1", "123", "n"])
    assert steps_paper_telegram.step_telegram(
        section="telegram",
        installed_tier="full",
        current_step=6,
        env_updates={},
        settings_updates={},
        ask_step=lambda *a, **k: next(it_500),
    ) == (7, True)

    def tg_boom(*a: Any, **k: Any) -> Any:
        raise RuntimeError("tok1 leaked")

    monkeypatch.setattr(urllib.request, "urlopen", tg_boom)
    it_err = iter(["tok1", "123", "y"])
    assert steps_paper_telegram.step_telegram(
        section="telegram",
        installed_tier="full",
        current_step=6,
        env_updates={},
        settings_updates={},
        ask_step=lambda *a, **k: next(it_err),
    ) == (7, True)

    monkeypatch.setattr(steps_paper_telegram.Confirm, "ask", staticmethod(lambda *a, **k: False))
    it_noc = iter(["tok1", "123", "n"])
    assert steps_paper_telegram.step_telegram(
        section="telegram",
        installed_tier="full",
        current_step=6,
        env_updates={},
        settings_updates={},
        ask_step=lambda *a, **k: next(it_noc),
    ) == (7, True)


# ---------------------------------------------------------------------------
# runner.py
# ---------------------------------------------------------------------------


def test_runner_wrappers_and_headless(monkeypatch: pytest.MonkeyPatch) -> None:
    wiz = SetupWizard("custom.yaml")
    monkeypatch.setattr(runner, "detect_mt5_path", lambda: "p")
    monkeypatch.setattr(runner, "detect_9router_status", lambda: {"running": False})
    monkeypatch.setattr(runner, "get_missing_setup_items", lambda: {"mt5": True})
    monkeypatch.setattr(runner, "test_mt5_connection", lambda *a: True)
    monkeypatch.setattr(runner, "test_db_connection", lambda *a: False)
    monkeypatch.setattr(runner, "test_llm_connection", lambda *a: True)

    assert wiz.detect_mt5_path() == "p"
    assert wiz.detect_9router_status() == {"running": False}
    assert wiz.get_missing_setup_items() == {"mt5": True}
    assert wiz._test_mt5_connection("1", "p", "s", "") is True
    assert wiz._test_db_connection("u") is False
    assert wiz._test_llm_connection("gemini", "k") is True

    # Non-tty returns False
    monkeypatch.setattr(sys, "stdin", io.StringIO(""))
    assert wiz.run_wizard() is False


def test_runner_run_wizard_full_and_failure_paths(monkeypatch: pytest.MonkeyPatch, tmp_path: Path) -> None:
    from monika.core.config.atomic_writer import AtomicConfigWriter
    from monika.core.config.env_file_manager import EnvFileManager
    import monika.core.config.settings as cfg_settings
    import monika.core.paths as core_paths

    fake_stdin = SimpleNamespace(isatty=lambda: True)
    monkeypatch.setattr(sys, "stdin", fake_stdin)

    settings_file = tmp_path / "settings.yaml"
    settings_file.write_text("installation_tier: trial\n", encoding="utf-8")
    env_file = tmp_path / ".env"

    monkeypatch.setattr(core_paths, "get_repo_root", lambda: tmp_path)
    monkeypatch.setattr(EnvFileManager, "get_active_env_path", staticmethod(lambda: env_file))
    monkeypatch.setattr(cfg_settings, "get_installation_tier", lambda path=None: "full")

    # Stub all 6 steps to test loop (including back step), password ask_step, quick mode, persistence
    def fake_step1(
        *, section: str, current_step: int, env_updates: dict[str, str], settings_updates: dict[str, Any], ask_step: Any
    ) -> tuple[int, bool]:
        # Exercise _ask_step with password+default (empty keeps default, non-empty replaces)
        assert ask_step("Pass", default="secret_1234", password=True) == "secret_1234"
        assert ask_step("Pass", default="1234", password=True) == "new_pw"
        assert ask_step("Plain", default="d") == "v"
        env_updates["GEMINI_API_KEY"] = "g_key"
        return 2, True

    step2_calls = [0]

    def fake_step2(**kw: Any) -> tuple[int, bool]:
        step2_calls[0] += 1
        if step2_calls[0] == 1:
            return 1, True  # exercise back-step loop
        kw["env_updates"]["DATABASE_URL"] = "postgresql+asyncpg://x"
        return 3, True

    def fake_step3(**kw: Any) -> tuple[int, bool]:
        kw["settings_updates"].setdefault("llm", {}).setdefault("nine_router", {})["enabled"] = True
        return 4, True

    monkeypatch.setattr(runner, "step_broker", fake_step1)
    monkeypatch.setattr(runner, "step_db", fake_step2)
    monkeypatch.setattr(runner, "step_llm", fake_step3)
    monkeypatch.setattr(runner, "step_risk", lambda **kw: (5, True))
    monkeypatch.setattr(runner, "step_paper", lambda **kw: (6, True))
    monkeypatch.setattr(runner, "step_telegram", lambda **kw: (7, True))

    prompt_answers = iter(["1", "", "new_pw", "v", "", "new_pw", "v"])
    monkeypatch.setattr(runner.Prompt, "ask", staticmethod(lambda *a, **k: next(prompt_answers)))
    monkeypatch.setattr(runner, "get_missing_setup_items", lambda: {"mt5": True, "db": False, "llm": True})
    monkeypatch.setattr(EnvFileManager, "update_env_values", staticmethod(lambda *a, **k: True))
    monkeypatch.setattr(AtomicConfigWriter, "update_in_place", staticmethod(lambda *a, **k: None))

    wiz = SetupWizard(str(settings_file))
    assert wiz.run_wizard(section="all", quick=True) is True
    assert (tmp_path / ".monika_tier").read_text(encoding="utf-8").strip() == "trial"

    # Full tier + section != "all" (skips env_updates empty branch) + tier marker write error suppressed
    monkeypatch.setattr(
        runner,
        "step_broker",
        lambda **kw: (2, True),
    )
    monkeypatch.setattr(runner, "step_db", lambda **kw: (3, True))
    monkeypatch.setattr(runner, "step_llm", lambda **kw: (4, True))
    orig_open = builtins.open

    def fail_tier_open(file: Any, *a: Any, **k: Any) -> Any:
        if str(file).endswith(".monika_tier"):
            raise OSError("read-only")
        return orig_open(file, *a, **k)

    monkeypatch.setattr(builtins, "open", fail_tier_open)
    assert wiz.run_wizard(section="risk", quick=False) is True
    monkeypatch.setattr(builtins, "open", orig_open)

    # Failure paths: env raise, env returns False, config update raises
    monkeypatch.setattr(runner, "step_broker", lambda **kw: (kw["env_updates"].__setitem__("K", "V") or 2, True))
    monkeypatch.setattr(runner.Prompt, "ask", staticmethod(lambda *a, **k: "2"))

    def env_boom(*a: Any, **k: Any) -> bool:
        raise OSError("disk full")

    monkeypatch.setattr(EnvFileManager, "update_env_values", staticmethod(env_boom))
    assert wiz.run_wizard(section="all") is False

    monkeypatch.setattr(runner.Prompt, "ask", staticmethod(lambda *a, **k: "2"))
    monkeypatch.setattr(EnvFileManager, "update_env_values", staticmethod(lambda *a, **k: False))
    assert wiz.run_wizard(section="all") is False

    monkeypatch.setattr(runner.Prompt, "ask", staticmethod(lambda *a, **k: "2"))
    monkeypatch.setattr(EnvFileManager, "update_env_values", staticmethod(lambda *a, **k: True))

    def cfg_boom(*a: Any, **k: Any) -> None:
        raise ValueError("yaml err")

    monkeypatch.setattr(AtomicConfigWriter, "update_in_place", staticmethod(cfg_boom))
    assert wiz.run_wizard(section="all") is False
