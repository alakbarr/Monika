from __future__ import annotations

from pathlib import Path

import pytest
import pytest_asyncio
from httpx import ASGITransport, AsyncClient
from sqlalchemy.ext.asyncio import AsyncSession, async_sessionmaker

import monika.infrastructure.database.db as database_db
from monika.application.agent.estop import disarm_estop
from monika.core.security.http_auth import LocalAdminTokenManager
from monika.interfaces.dashboard.api import _dependencies, app

_ISOLATED_ENV_VARS = (
    "DASHBOARD_API_KEY",
    "DASHBOARD_AUTH_TOKEN",
    "DASHBOARD_PORT",
    "DASHBOARD_HOST",
    "DASHBOARD_ALLOWED_IPS",
    "DASHBOARD_ALLOWED_ORIGINS",
    "DASHBOARD_DISABLE_DOCS",
    "MONIKA_ENABLE_WEB_PTY",
    "MONIKA_ORDER_SIGNING_SECRET",
    "SETTINGS_PATH",
    "WEBHOOK_SECRET",
    "GEMINI_API_KEY",
    "OPENAI_API_KEY",
    "ANTHROPIC_API_KEY",
    "TELEGRAM_BOT_TOKEN",
)


@pytest.fixture(autouse=True)
def _isolate_dashboard_env(monkeypatch: pytest.MonkeyPatch, tmp_path: Path):
    """Isolate dashboard integration tests from local .env keys and workspace files."""
    for var in _ISOLATED_ENV_VARS:
        monkeypatch.delenv(var, raising=False)
    isolated_settings = tmp_path / "settings.yaml"
    isolated_settings.write_text("paper_trading:\n  enabled: true\n", encoding="utf-8")
    monkeypatch.setenv("SETTINGS_PATH", str(isolated_settings))
    _dependencies.clear()
    LocalAdminTokenManager.reset_for_tests()
    disarm_estop()
    yield
    _dependencies.clear()
    LocalAdminTokenManager.reset_for_tests()
    disarm_estop()


@pytest.fixture
def real_db_factory(db_session: AsyncSession, monkeypatch: pytest.MonkeyPatch):
    """Bind dashboard DB accessors to the test's real in-memory SQLite session factory."""
    factory = async_sessionmaker(db_session.bind, class_=AsyncSession, expire_on_commit=False)
    monkeypatch.setattr(database_db, "AsyncSessionLocal", factory)
    monkeypatch.setattr(database_db, "get_sessionmaker", lambda: factory)
    monkeypatch.setattr(database_db, "get_engine", lambda: db_session.bind)
    monkeypatch.setattr(database_db, "engine", db_session.bind)
    return factory


@pytest_asyncio.fixture
async def dashboard_async_client(real_db_factory):
    """AsyncClient backed by ASGITransport and real SQLite db_session."""
    transport = ASGITransport(app=app, client=("127.0.0.1", 50000))
    async with AsyncClient(transport=transport, base_url="http://test") as client:
        yield client
