from tests.conftest import create_mock_async_session
import pytest
import logging
import os
from unittest.mock import AsyncMock, patch, MagicMock
from monika.core.telemetry.activity_logger import (
    setup_logging,
    shutdown_logging,
    ActivityLogger,
    get_activity_logger,
    CATEGORIES,
)


class TestActivityLogger:
    def test_setup_logging(self, tmpdir):
        log_dir = str(tmpdir.mkdir("logs"))
        logger = setup_logging(log_dir=log_dir, level=logging.DEBUG)

        assert logger.name == "TradingAgent"
        assert logger.level == logging.DEBUG
        assert len(logger.handlers) >= 3  # file, error_file, console

        # Test calling again returns same logger
        logger2 = setup_logging(log_dir=log_dir)
        assert logger2 is logger

        # Clean up handlers so it doesn't affect other tests
        shutdown_logging()

    def test_get_activity_logger(self):
        logger1 = get_activity_logger()
        logger2 = get_activity_logger()
        assert isinstance(logger1, ActivityLogger)
        assert logger1 is logger2

    @pytest.mark.asyncio
    @patch("monika.infrastructure.database.db.get_session")
    async def test_log_success(self, mock_get_session):
        from monika.core.telemetry.sinks import set_telemetry_sink
        from monika.infrastructure.database.telemetry_sinks import DbTelemetrySink

        mock_session = create_mock_async_session()
        mock_session.add = MagicMock()

        # Set up async context manager mock
        mock_ctx = AsyncMock()
        mock_ctx.__aenter__.return_value = mock_session
        mock_get_session.return_value = mock_ctx

        def assign_id(entry):
            entry.id = 123

        mock_session.add.side_effect = assign_id

        set_telemetry_sink(DbTelemetrySink())
        logger = ActivityLogger()
        res = await logger.log("trading", "test message", related_id=1)

        assert res == 123
        mock_session.add.assert_called_once()
        mock_session.commit.assert_awaited_once()

    @pytest.mark.asyncio
    @patch("monika.infrastructure.database.db.get_session")
    async def test_log_invalid_category(self, mock_get_session):
        from monika.core.telemetry.sinks import set_telemetry_sink
        from monika.infrastructure.database.telemetry_sinks import DbTelemetrySink

        mock_session = create_mock_async_session()
        mock_session.add = MagicMock()
        mock_ctx = AsyncMock()
        mock_ctx.__aenter__.return_value = mock_session
        mock_get_session.return_value = mock_ctx

        set_telemetry_sink(DbTelemetrySink())
        logger = ActivityLogger()
        await logger.log("invalid_cat", "test message")

        # Should fallback to 'system'
        added_entry = mock_session.add.call_args[0][0]
        assert added_entry.category == "system"

    @pytest.mark.asyncio
    @patch("monika.infrastructure.database.db.get_session")
    async def test_log_exception(self, mock_get_session):
        from monika.core.telemetry.sinks import set_telemetry_sink
        from monika.infrastructure.database.telemetry_sinks import DbTelemetrySink

        # Simulate DB exception
        mock_get_session.side_effect = Exception("DB Error")

        set_telemetry_sink(DbTelemetrySink())
        logger = ActivityLogger()
        res = await logger.log("trading", "test message")

        # Should catch exception and return None without crashing
        assert res is None

    @pytest.mark.asyncio
    async def test_category_shortcuts(self):
        logger = ActivityLogger()
        with patch.object(logger, "log", new_callable=AsyncMock, return_value=101) as mock_log:
            r1 = await logger.trading("test")
            assert r1 == 101
            assert mock_log.await_args.args == ("trading", "test", None, "system")

            r2 = await logger.analysis("test")
            assert r2 == 101
            assert mock_log.await_args.args == ("analysis", "test", None, "ai_agent")

            r3 = await logger.risk("test")
            assert r3 == 101
            assert mock_log.await_args.args == ("risk", "test", None, "risk_gate")

            r4 = await logger.system("test")
            assert r4 == 101
            assert mock_log.await_args.args == ("system", "test", None, "system")

            r5 = await logger.scraping("test")
            assert r5 == 101
            assert mock_log.await_args.args == ("scraping", "test", None, "scraper")

            r6 = await logger.telegram("test")
            assert r6 == 101
            assert mock_log.await_args.args == ("telegram", "test", None, "telegram")
            assert mock_log.await_count == 6

    @pytest.mark.asyncio
    @patch("monika.infrastructure.database.db.get_session")
    async def test_bulk(self, mock_get_session):
        from monika.core.telemetry.sinks import set_telemetry_sink
        from monika.infrastructure.database.telemetry_sinks import DbTelemetrySink

        mock_session = create_mock_async_session()
        mock_session.add = MagicMock()
        mock_ctx = AsyncMock()
        mock_ctx.__aenter__.return_value = mock_session
        mock_get_session.return_value = mock_ctx

        set_telemetry_sink(DbTelemetrySink())
        logger = ActivityLogger()
        entries = [
            {"category": "trading", "description": "msg1"},
            {"category": "invalid", "description": "msg2"},
        ]

        res = await logger.bulk(entries)

        assert res == 2
        assert mock_session.add.call_count == 2
        mock_session.commit.assert_awaited_once()

    @pytest.mark.asyncio
    async def test_bulk_empty(self):
        logger = ActivityLogger()
        res = await logger.bulk([])
        assert res == 0

    def test_third_party_logger_formatting_and_redaction(self, tmpdir):
        log_dir = str(tmpdir.mkdir("logs"))
        setup_logging(log_dir=log_dir, level=logging.INFO)

        httpx_logger = logging.getLogger("httpx")
        secret_token = "123456789:ABCdefGhIJKlmNoPQRsTUVwxyZ123456789"
        httpx_logger.info(f'HTTP Request: POST https://api.telegram.org/bot{secret_token}/getUpdates "HTTP/1.1 200 OK"')

        agent_log_path = os.path.join(log_dir, "agent.log")
        assert os.path.exists(agent_log_path)
        with open(agent_log_path, "r", encoding="utf-8") as f:
            content = f.read()

        assert secret_token not in content
        assert "[REDACTED_TELEGRAM_TOKEN]" in content
        assert (
            " | INFO     | httpx | HTTP Request: POST https://api.telegram.org/bot[REDACTED_TELEGRAM_TOKEN]/getUpdates"
            in content
        )

        # Cleanup
        shutdown_logging()

    def test_telegram_token_redaction_not_corrupted_by_short_vault_secret(self, tmpdir):
        from monika.core.security.credential_vault import vault

        log_dir = str(tmpdir.mkdir("logs_vault"))
        vault.set_secret("MT5_ACCOUNT", "123456")
        try:
            setup_logging(log_dir=log_dir, level=logging.INFO)
            httpx_logger = logging.getLogger("httpx")
            secret_token = "123456789:ABCdefGhIJKlmNoPQRsTUVwxyZ123456789"
            httpx_logger.info(
                f'HTTP Request: POST https://api.telegram.org/bot{secret_token}/getUpdates "HTTP/1.1 200 OK"'
            )

            agent_log_path = os.path.join(log_dir, "agent.log")
            with open(agent_log_path, "r", encoding="utf-8") as f:
                content = f.read()

            assert secret_token not in content
            assert "[REDACTED_TELEGRAM_TOKEN]" in content
            assert "bot***[REDACTED]***" not in content
        finally:
            vault.delete_secret("MT5_ACCOUNT")
            shutdown_logging()
            assert vault.mask_sensitive("order-123456-ok") == "order-123456-ok"

    def test_sensitive_data_filter_preserves_numeric_formatting(self):
        from monika.core.security.log_redactor import SensitiveDataFilter

        flt = SensitiveDataFilter()
        rec_tuple = logging.LogRecord(
            name="test.logger",
            level=logging.INFO,
            pathname=__file__,
            lineno=1,
            msg="Count=%d Val=%.2f Token=%s",
            args=(42, 3.14, "sk-proj-1234567890abcdefghijklmnop"),
            exc_info=None,
        )
        assert flt.filter(rec_tuple) is True
        formatted = rec_tuple.getMessage()
        assert formatted == "Count=42 Val=3.14 Token=[REDACTED_OPENAI_KEY]"

        rec_dict = logging.LogRecord(
            name="test.logger",
            level=logging.INFO,
            pathname=__file__,
            lineno=1,
            msg="N=%(n)d Key=%(k)s",
            args=({"n": 7, "k": "gsk_1234567890abcdefghijklmnop"},),
            exc_info=None,
        )
        assert flt.filter(rec_dict) is True
        assert rec_dict.getMessage() == "N=7 Key=[REDACTED_GROQ_KEY]"

    @pytest.mark.asyncio
    async def test_init_db_operational_alembic_branch_registers_telemetry_sink(self):
        import monika.infrastructure.database.db as db_mod
        from monika.core.telemetry.sinks import get_telemetry_sink, set_telemetry_sink
        from monika.infrastructure.database.telemetry_sinks import DbTelemetrySink

        prev_sink = get_telemetry_sink()
        set_telemetry_sink(None)
        fake_eng = MagicMock()
        fake_eng.url = "sqlite+aiosqlite:///:memory:"
        try:
            with (
                patch.object(db_mod, "is_running_under_test_suite", return_value=False),
                patch.object(db_mod, "engine", fake_eng),
                patch("alembic.command.upgrade") as mock_upgrade,
            ):
                await db_mod.init_db()
                mock_upgrade.assert_called_once()
                assert isinstance(get_telemetry_sink(), DbTelemetrySink)
        finally:
            set_telemetry_sink(prev_sink)
