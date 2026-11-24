import asyncio
import os
from unittest.mock import AsyncMock, MagicMock, patch

import pytest

from monika.interfaces.telegram.bot import TelegramBot
from tests.conftest import create_mock_async_session


class TestTelegramBot:
    @patch.dict(
        os.environ,
        {"TELEGRAM_BOT_TOKEN": "123:test", "TELEGRAM_ADMIN_CHAT_ID": "123", "TELEGRAM_ALLOWED_USERS": "123,456"},
    )
    @patch("monika.interfaces.telegram.bot.ApplicationBuilder")
    def test_init(self, mock_builder):
        bot = TelegramBot({})
        assert bot.token == "123:test"
        assert bot.admin_chat_id == 123
        assert bot.allowed_user_ids == {123, 456}
        mock_builder.return_value.token.assert_called_with("123:test")

    @patch.dict(os.environ, {"TELEGRAM_BOT_TOKEN": "", "TELEGRAM_ADMIN_CHAT_ID": "123"})
    def test_init_no_token(self):
        bot = TelegramBot({})
        assert bot._app is None

    @pytest.mark.asyncio
    @patch.dict(os.environ, {"TELEGRAM_BOT_TOKEN": "123:test", "TELEGRAM_ADMIN_CHAT_ID": "123"})
    @patch("monika.interfaces.telegram.bot.ApplicationBuilder")
    async def test_start(self, mock_builder):
        mock_app = AsyncMock()
        mock_app.add_handler = MagicMock()
        mock_app.add_error_handler = MagicMock()
        mock_app.__aenter__ = AsyncMock(return_value=mock_app)
        mock_app.__aexit__ = AsyncMock(return_value=None)
        mock_app.start = AsyncMock()
        mock_app.initialize = AsyncMock()
        mock_app.stop = AsyncMock()
        mock_app.updater.start_polling = AsyncMock()
        mock_app.updater.stop = AsyncMock()

        builder_inst = mock_builder.return_value
        builder_inst.token.return_value = builder_inst
        builder_inst.connect_timeout.return_value = builder_inst
        builder_inst.read_timeout.return_value = builder_inst
        builder_inst.write_timeout.return_value = builder_inst
        builder_inst.pool_timeout.return_value = builder_inst
        builder_inst.get_updates_connect_timeout.return_value = builder_inst
        builder_inst.get_updates_read_timeout.return_value = builder_inst
        builder_inst.get_updates_write_timeout.return_value = builder_inst
        builder_inst.connection_pool_size.return_value = builder_inst
        builder_inst.socket_options.return_value = builder_inst
        builder_inst.get_updates_socket_options.return_value = builder_inst
        builder_inst.proxy.return_value = builder_inst
        builder_inst.get_updates_proxy.return_value = builder_inst
        builder_inst.build.return_value = mock_app

        bot = TelegramBot({})

        # Cancel the task once start_polling has been reached
        import asyncio
        import contextlib

        polling_started = asyncio.Event()
        orig_start_polling = mock_app.updater.start_polling

        async def _signal_polling(*args, **kwargs):
            polling_started.set()
            return await orig_start_polling(*args, **kwargs)

        mock_app.updater.start_polling = AsyncMock(side_effect=_signal_polling)

        async def run_and_cancel():
            task = asyncio.create_task(bot.start())
            await asyncio.wait_for(polling_started.wait(), timeout=1.0)
            await asyncio.sleep(0)
            task.cancel()
            with contextlib.suppress(asyncio.CancelledError):
                await task

        await run_and_cancel()
        assert bot._app is mock_app
        assert bot.is_running is False
        assert mock_app.start.await_count == 1
        assert mock_app.updater.start_polling.await_count == 1

    @pytest.mark.asyncio
    async def test_send_notification(self):
        bot = TelegramBot({})
        bot._app = MagicMock()
        bot.admin_chat_id = 123
        bot._is_running = True
        bot._app.bot.send_message = AsyncMock()

        await bot.send_notification("Test msg")
        bot._app.bot.send_message.assert_called_once()
        assert bot._app.bot.send_message.call_args[1]["chat_id"] == 123
        assert bot._app.bot.send_message.call_args[1]["text"] == "Test msg"

    @pytest.mark.asyncio
    async def test_auth_guards(self):
        bot = TelegramBot({})
        bot._router = MagicMock()
        update = MagicMock()
        update.effective_user.id = 123

        bot._router.is_authorized.return_value = True
        assert bot._is_authorized(update) is True

        bot._router.is_admin.return_value = False
        assert bot._is_admin(update) is False

        update.message.reply_text = AsyncMock()
        await bot._reject_non_admin(update)
        update.message.reply_text.assert_called_once()

    @pytest.mark.asyncio
    async def test_cmd_start_and_help(self):
        bot = TelegramBot({})
        bot._is_authorized = MagicMock(return_value=True)
        update = MagicMock()
        update.message.reply_text = AsyncMock()

        await bot._cmd_start(update, MagicMock())
        update.message.reply_text.assert_called_once()

        update.message.reply_text.reset_mock()
        await bot._cmd_help(update, MagicMock())
        assert update.message.reply_text.call_count >= 1

    @pytest.mark.asyncio
    async def test_cmd_status_positions_brief_history_risk_vix(self):
        bot = TelegramBot({})
        bot._is_authorized = MagicMock(return_value=True)

        # Mock builders
        bot._build_status_text = AsyncMock(return_value="status")
        bot._build_positions_text = AsyncMock(return_value="positions")
        bot._build_brief_text = AsyncMock(return_value="brief")
        bot._build_history_text = AsyncMock(return_value="history")
        bot._build_risk_text = AsyncMock(return_value="risk")
        bot._build_vix_text = AsyncMock(return_value="vix")

        update = MagicMock()
        update.message.reply_text = AsyncMock()
        update.message.chat.send_action = AsyncMock()
        ctx = MagicMock()

        await bot._cmd_status(update, ctx)
        await bot._cmd_positions(update, ctx)
        await bot._cmd_brief(update, ctx)
        await bot._cmd_history(update, ctx)
        await bot._cmd_risk(update, ctx)
        await bot._cmd_vix(update, ctx)

        assert update.message.reply_text.call_count == 6

    @pytest.mark.asyncio
    @patch("monika.infrastructure.database.db.get_session")
    @patch("monika.domain.risk.risk_gate.RiskGate")
    async def test_cmd_pause_resume(self, mock_risk_gate_cls, mock_get_session):
        bot = TelegramBot({})
        bot._is_authorized = MagicMock(return_value=True)
        bot._is_admin = MagicMock(return_value=True)

        mock_session = create_mock_async_session()
        mock_session.add = MagicMock()
        mock_exec_res = MagicMock()
        mock_exec_res.scalar_one_or_none.return_value = None
        mock_session.execute.return_value = mock_exec_res
        mock_ctx = AsyncMock()
        mock_ctx.__aenter__.return_value = mock_session
        mock_get_session.return_value = mock_ctx

        mock_risk_gate = mock_risk_gate_cls.return_value
        mock_risk_gate.pause_trading = AsyncMock()
        mock_risk_gate.resume_trading = AsyncMock()

        update = MagicMock()
        update.message.reply_text = AsyncMock()
        ctx = MagicMock()
        ctx.args = ["maintenance", "-y"]

        await bot._cmd_pause(update, ctx)
        assert mock_risk_gate.pause_trading.await_count == 1
        pause_reply = str(update.message.reply_text.call_args_list[0].args[0])
        assert "PAUSED" in pause_reply or "JEDA" in pause_reply or "maintenance" in pause_reply

        await bot._cmd_resume(update, ctx)
        assert mock_risk_gate.resume_trading.await_count == 1
        resume_reply = str(update.message.reply_text.call_args_list[-1].args[0])
        assert "RESUMED" in resume_reply

    @pytest.mark.asyncio
    async def test_cmd_kill_close_run_backtest(self):
        bot = TelegramBot({})
        bot._is_authorized = MagicMock(return_value=True)
        bot._is_admin = MagicMock(return_value=True)

        update = MagicMock()
        update.message.reply_text = AsyncMock()
        ctx = MagicMock()

        await bot._cmd_kill(update, ctx)
        assert update.message.reply_text.call_count == 1

        ctx.args = ["123"]
        await bot._cmd_close(update, ctx)
        assert update.message.reply_text.call_count == 2

        await bot._cmd_run(update, ctx)
        # without cycle_scheduler, it prints 2 messages
        assert update.message.reply_text.call_count == 4

        await bot._cmd_backtest(update, ctx)
        assert update.message.reply_text.call_count == 5

    @pytest.mark.asyncio
    @patch("monika.infrastructure.database.db.get_session")
    async def test_handle_chat(self, mock_get_session):
        mock_session = create_mock_async_session()
        mock_ctx = AsyncMock()
        mock_ctx.__aenter__.return_value = mock_session
        mock_get_session.return_value = mock_ctx
        bot = TelegramBot({})
        bot._is_authorized = MagicMock(return_value=True)

        update = MagicMock()
        update.message.reply_text = AsyncMock()
        update.message.chat.send_action = AsyncMock()
        update.effective_user.id = 123

        mock_agent = MagicMock()
        from datetime import datetime, timezone

        mock_agent.last_active = datetime.now(timezone.utc)
        mock_agent.handle = AsyncMock(return_value=("Test reply", MagicMock(description="Action", action_id="1")))
        bot._chat_agents[123] = mock_agent

        await bot._handle_chat(update, MagicMock())
        assert update.message.reply_text.call_count == 2  # 1 for reply, 1 for proposed action

    @pytest.mark.asyncio
    @patch("monika.infrastructure.database.db.get_session")
    async def test_handle_callback(self, mock_get_session):
        mock_session = create_mock_async_session()
        mock_ctx = AsyncMock()
        mock_ctx.__aenter__.return_value = mock_session
        mock_get_session.return_value = mock_ctx
        bot = TelegramBot({})
        bot._is_authorized = MagicMock(return_value=True)
        bot._is_admin = MagicMock(return_value=True)

        update = MagicMock()
        update.callback_query.answer = AsyncMock()
        update.callback_query.edit_message_text = AsyncMock()

        # Test cancel
        update.callback_query.data = "cancel"
        await bot._handle_callback(update, MagicMock())
        assert update.callback_query.edit_message_text.await_args is not None
        assert update.callback_query.edit_message_text.await_args.args[0] == "[GAGAL] Dibatalkan."

        # Test confirm
        update.callback_query.data = "confirm:1"
        update.effective_user.id = 123
        mock_agent = MagicMock()
        mock_agent.confirm_action = AsyncMock(return_value=(True, "Success"))
        mock_agent.approve_for_session = AsyncMock(return_value=(True, "Session approved"))
        mock_agent._pending_actions = {"1": MagicMock()}
        bot._chat_agents[123] = mock_agent
        await bot._handle_callback(update, MagicMock())
        assert update.callback_query.edit_message_text.await_args.args[0] == "Success"

        # Test allow_session
        update.callback_query.data = "allow_session:1"
        await bot._handle_callback(update, MagicMock())
        assert mock_agent.approve_for_session.await_args.args == ("1",)
        assert update.callback_query.edit_message_text.await_args.args[0] == "Session approved"
        assert update.callback_query.answer.await_count == 3

    def test_chunk_text(self):
        bot = TelegramBot({})
        text = "a" * 5000
        chunks = bot._chunk_text(text, 4000)
        assert len(chunks) == 2
        assert len(chunks[0]) == 4000
        assert len(chunks[1]) == 1000

    def test_chunk_text_markdown_code_block_balancing(self):
        bot = TelegramBot({})
        code_body = "x = 1\n" * 300  # ~1800 chars
        text = f"```python\n{code_body}```"
        chunks = bot._chunk_text(text, max_len=1000)
        assert len(chunks) >= 2
        # Verify every chunk has balanced triple backticks
        for i, chunk in enumerate(chunks):
            assert chunk.count("```") % 2 == 0, f"Chunk {i} has unbalanced code block: {chunk}"

    def test_chunk_text_markdown_bold_and_italic_balancing(self):
        bot = TelegramBot({})
        bold_text = "*" + ("important words " * 200) + "*"
        chunks = bot._chunk_text(bold_text, max_len=1000)
        assert len(chunks) >= 2
        for i, chunk in enumerate(chunks):
            assert chunk.count("*") % 2 == 0, f"Chunk {i} has unbalanced bold asterisks: {chunk}"

    def test_chunk_text_single_short_message_unclosed_entity_balancing(self):
        """Memverifikasi bahwa pesan pendek (<4000 karakter) yang memiliki tag unclosed tetap diseimbangkan."""
        bot = TelegramBot({})
        # Unclosed code block
        assert bot._chunk_text("```python\nprint('hello')")[0].endswith("```")
        # Unclosed bold
        assert bot._chunk_text("Hasil analisis: *BULLISH")[0] == "Hasil analisis: *BULLISH*"
        # Unclosed italic
        assert bot._chunk_text("Status: _ACTIVE")[0] == "Status: _ACTIVE_"
        # Unclosed inline code
        assert bot._chunk_text("Variable `USD_JPY")[0] == "Variable `USD_JPY`"

    @pytest.mark.asyncio
    @patch("monika.infrastructure.database.db.get_session")
    async def test_cmd_tearsheet(self, mock_get_session):
        bot = TelegramBot({})
        bot._is_authorized = MagicMock(return_value=True)

        mock_session = create_mock_async_session()
        mock_result = MagicMock()

        from datetime import datetime, timezone
        from monika.infrastructure.database.models import PaperTradeRecord

        mock_trade = MagicMock(spec=PaperTradeRecord)
        mock_trade.symbol = "EURUSD"
        mock_trade.pnl_usd = 150.0
        mock_trade.pnl_pct = 1.5
        mock_trade.closed_at = datetime.now(timezone.utc)
        mock_result.scalars.return_value.all.return_value = [mock_trade]

        mock_session.execute.return_value = mock_result
        mock_ctx = AsyncMock()
        mock_ctx.__aenter__.return_value = mock_session
        mock_get_session.return_value = mock_ctx

        update = MagicMock()
        update.message.reply_text = AsyncMock()
        update.message.chat.send_action = AsyncMock()
        ctx = MagicMock()
        ctx.args = ["14"]

        await bot._cmd_tearsheet(update, ctx)
        assert update.message.reply_text.call_count >= 1
        call_args = update.message.reply_text.call_args[0][0]
        assert "Executive Quant Tearsheet" in call_args

    @pytest.mark.asyncio
    @patch.dict(os.environ, {"TELEGRAM_BOT_TOKEN": "123:test", "TELEGRAM_ADMIN_CHAT_ID": "123"})
    @patch("monika.interfaces.telegram.bot.ApplicationBuilder")
    async def test_start_passes_error_callback_and_routes_to_process_error(self, mock_builder):
        """Verify start_polling receives an error_callback that delegates to app.process_error."""
        mock_app = AsyncMock()
        mock_app.add_handler = MagicMock()
        mock_app.add_error_handler = MagicMock()
        mock_app.create_task = MagicMock()
        mock_app.process_error = MagicMock()
        mock_app.start = AsyncMock()
        mock_app.initialize = AsyncMock()
        mock_app.stop = AsyncMock()
        mock_app.updater.start_polling = AsyncMock()
        mock_app.updater.stop = AsyncMock()

        builder_inst = mock_builder.return_value
        builder_inst.token.return_value = builder_inst
        builder_inst.connect_timeout.return_value = builder_inst
        builder_inst.read_timeout.return_value = builder_inst
        builder_inst.write_timeout.return_value = builder_inst
        builder_inst.pool_timeout.return_value = builder_inst
        builder_inst.get_updates_connect_timeout.return_value = builder_inst
        builder_inst.get_updates_read_timeout.return_value = builder_inst
        builder_inst.get_updates_write_timeout.return_value = builder_inst
        builder_inst.connection_pool_size.return_value = builder_inst
        builder_inst.socket_options.return_value = builder_inst
        builder_inst.get_updates_socket_options.return_value = builder_inst
        builder_inst.proxy.return_value = builder_inst
        builder_inst.get_updates_proxy.return_value = builder_inst
        builder_inst.build.return_value = mock_app

        bot = TelegramBot({})

        import asyncio
        import contextlib

        polling_started = asyncio.Event()
        orig_start_polling = mock_app.updater.start_polling

        async def _signal_polling(*args, **kwargs):
            polling_started.set()
            return await orig_start_polling(*args, **kwargs)

        mock_app.updater.start_polling = AsyncMock(side_effect=_signal_polling)

        async def run_and_cancel():
            task = asyncio.create_task(bot.start())
            await asyncio.wait_for(polling_started.wait(), timeout=1.0)
            await asyncio.sleep(0)
            task.cancel()
            with contextlib.suppress(asyncio.CancelledError):
                await task

        await run_and_cancel()
        mock_app.updater.start_polling.assert_called_once()
        _, kwargs = mock_app.updater.start_polling.call_args
        assert "error_callback" in kwargs
        error_cb = kwargs["error_callback"]
        assert callable(error_cb)

        # Trigger error_cb with a mock exception
        from telegram.error import NetworkError

        test_err = NetworkError("Bad Gateway")
        error_cb(test_err)
        mock_app.create_task.assert_called_once()
        mock_app.process_error.assert_called_once_with(error=test_err, update=None)

    def test_ignore_network_error_filter(self):
        """Verify IgnoreNetworkErrorFilter suppresses NetworkError/Bad Gateway and allows others."""
        import logging
        from monika.interfaces.telegram.bot import IgnoreNetworkErrorFilter
        from telegram.error import NetworkError

        flt = IgnoreNetworkErrorFilter()

        # Record with NetworkError
        try:
            raise NetworkError("Bad Gateway")
        except Exception:
            import sys

            rec_net = logging.LogRecord("test", logging.ERROR, "test.py", 10, "msg", (), sys.exc_info())
            assert flt.filter(rec_net) is False

        # Record with ValueError (non-network)
        try:
            raise ValueError("Something unexpected")
        except Exception:
            import sys

            rec_val = logging.LogRecord("test", logging.ERROR, "test.py", 10, "msg", (), sys.exc_info())
            assert flt.filter(rec_val) is True

        # Record without exc_info
        rec_plain = logging.LogRecord("test", logging.INFO, "test.py", 10, "msg", (), None)
        assert flt.filter(rec_plain) is True

    @patch("monika.interfaces.telegram.bot.ApplicationBuilder")
    def test_init_with_timeouts_and_proxy(self, mock_builder):
        """Verify custom timeouts and proxy URL are passed to ApplicationBuilder."""
        b_inst = mock_builder.return_value
        b_inst.token.return_value = b_inst
        b_inst.connect_timeout.return_value = b_inst
        b_inst.read_timeout.return_value = b_inst
        b_inst.write_timeout.return_value = b_inst
        b_inst.pool_timeout.return_value = b_inst
        b_inst.get_updates_connect_timeout.return_value = b_inst
        b_inst.get_updates_read_timeout.return_value = b_inst
        b_inst.get_updates_write_timeout.return_value = b_inst
        b_inst.connection_pool_size.return_value = b_inst
        b_inst.socket_options.return_value = b_inst
        b_inst.get_updates_socket_options.return_value = b_inst
        b_inst.proxy.return_value = b_inst
        b_inst.get_updates_proxy.return_value = b_inst
        b_inst.build.return_value = MagicMock()

        custom_settings = {
            "telegram": {
                "connect_timeout": 15.0,
                "read_timeout": 30.0,
                "write_timeout": 12.0,
                "pool_timeout": 8.0,
                "get_updates_read_timeout": 40.0,
                "proxy_url": "http://127.0.0.1:8080",
            }
        }
        with patch.dict(os.environ, {"TELEGRAM_BOT_TOKEN": "123:test"}):
            bot = TelegramBot(custom_settings)
            assert bot._consecutive_network_errors == 0
            b_inst.connect_timeout.assert_called_with(15.0)
            b_inst.read_timeout.assert_called_with(30.0)
            b_inst.write_timeout.assert_called_with(12.0)
            b_inst.pool_timeout.assert_called_with(8.0)
            b_inst.get_updates_read_timeout.assert_called_with(40.0)
            b_inst.proxy.assert_called_with("http://127.0.0.1:8080")
            b_inst.get_updates_proxy.assert_called_with("http://127.0.0.1:8080")

    @pytest.mark.asyncio
    async def test_on_telegram_error_tiered_logging(self):
        """Verify transient network errors log at debug for 1-2 attempts and warning at 3+ attempts."""
        from telegram.error import NetworkError

        bot = TelegramBot({})
        mock_ctx = MagicMock()
        mock_ctx.error = NetworkError("Bad Gateway")

        with patch("monika.interfaces.telegram.bot.logger") as mock_logger:
            # 1st failure -> debug
            await bot._on_telegram_error(None, mock_ctx)
            assert bot._consecutive_network_errors == 1
            mock_logger.debug.assert_called_once()
            mock_logger.warning.assert_not_called()

            # 2nd failure -> debug
            mock_logger.reset_mock()
            await bot._on_telegram_error(None, mock_ctx)
            assert bot._consecutive_network_errors == 2
            mock_logger.debug.assert_called_once()
            mock_logger.warning.assert_not_called()

            # 3rd failure -> warning (consolidated notice)
            mock_logger.reset_mock()
            await bot._on_telegram_error(None, mock_ctx)
            assert bot._consecutive_network_errors == 3
            mock_logger.warning.assert_called_once()
            assert "consecutive failures: 3" in mock_logger.warning.call_args[0][0]

    @pytest.mark.asyncio
    async def test_on_any_update_connection_recovery(self):
        """Verify update interceptor logs recovery info and resets consecutive failure count."""
        bot = TelegramBot({})
        bot._consecutive_network_errors = 5

        update = MagicMock()
        context = MagicMock()

        with patch("monika.interfaces.telegram.bot.logger") as mock_logger:
            await bot._on_any_update(update, context)
            assert bot._consecutive_network_errors == 0
            mock_logger.info.assert_called_once()
            assert "recovered successfully after 5 network blips" in mock_logger.info.call_args[0][0]

            # Second update when counter is 0 should not log recovery info again
            mock_logger.reset_mock()
            await bot._on_any_update(update, context)
            assert bot._consecutive_network_errors == 0
            mock_logger.info.assert_not_called()

    @pytest.mark.asyncio
    @patch.dict(os.environ, {"TELEGRAM_BOT_TOKEN": "123:test", "TELEGRAM_ADMIN_CHAT_ID": "123"})
    @patch("monika.interfaces.telegram.bot.ApplicationBuilder")
    async def test_start_resilient_startup_retry(self, mock_builder):
        """Verify startup retries on transient NetworkError/httpx.ReadError and succeeds without crashing."""
        from telegram.error import NetworkError

        mock_app = AsyncMock()
        mock_app.add_handler = MagicMock()
        mock_app.add_error_handler = MagicMock()
        mock_app.start = AsyncMock()
        mock_app.stop = AsyncMock()
        mock_app.shutdown = AsyncMock()
        mock_app.updater.start_polling = AsyncMock()
        mock_app.updater.stop = AsyncMock()

        call_count = 0

        async def failing_initialize():
            nonlocal call_count
            call_count += 1
            if call_count <= 2:
                raise NetworkError("httpx.ReadError: ")
            return None

        mock_app.initialize = failing_initialize

        builder_inst = mock_builder.return_value
        builder_inst.token.return_value = builder_inst
        builder_inst.connect_timeout.return_value = builder_inst
        builder_inst.read_timeout.return_value = builder_inst
        builder_inst.write_timeout.return_value = builder_inst
        builder_inst.pool_timeout.return_value = builder_inst
        builder_inst.get_updates_connect_timeout.return_value = builder_inst
        builder_inst.get_updates_read_timeout.return_value = builder_inst
        builder_inst.get_updates_write_timeout.return_value = builder_inst
        builder_inst.connection_pool_size.return_value = builder_inst
        builder_inst.socket_options.return_value = builder_inst
        builder_inst.get_updates_socket_options.return_value = builder_inst
        builder_inst.proxy.return_value = builder_inst
        builder_inst.get_updates_proxy.return_value = builder_inst
        builder_inst.build.return_value = mock_app

        bot = TelegramBot({})

        # Mock wait_for so backoff doesn't delay test execution
        async def fast_wait_for(fut, timeout=None):
            if asyncio.iscoroutine(fut):
                fut.close()
            if bot._stop_event.is_set():
                return True
            raise asyncio.TimeoutError()

        with patch("asyncio.wait_for", side_effect=fast_wait_for):
            start_task = asyncio.create_task(bot.start())

            # Give it time to execute retries
            for _ in range(10):
                if bot.is_running:
                    break
                await asyncio.sleep(0.01)

            assert bot.is_running is True
            assert call_count == 3
            mock_app.start.assert_called_once()
            mock_app.updater.start_polling.assert_called_once()

            await bot.stop()
            await start_task
            assert bot.is_running is False

    @pytest.mark.asyncio
    @patch.dict(os.environ, {"TELEGRAM_BOT_TOKEN": "123:test", "TELEGRAM_ADMIN_CHAT_ID": "123"})
    @patch("monika.interfaces.telegram.bot.ApplicationBuilder")
    async def test_start_fails_fast_on_invalid_token(self, mock_builder):
        """Verify startup raises InvalidToken immediately without entering an infinite retry loop."""
        from telegram.error import InvalidToken

        mock_app = AsyncMock()
        mock_app.add_handler = MagicMock()
        mock_app.add_error_handler = MagicMock()
        mock_app.initialize = AsyncMock(side_effect=InvalidToken("Token was rejected"))

        builder_inst = mock_builder.return_value
        builder_inst.token.return_value = builder_inst
        builder_inst.connect_timeout.return_value = builder_inst
        builder_inst.read_timeout.return_value = builder_inst
        builder_inst.write_timeout.return_value = builder_inst
        builder_inst.pool_timeout.return_value = builder_inst
        builder_inst.get_updates_connect_timeout.return_value = builder_inst
        builder_inst.get_updates_read_timeout.return_value = builder_inst
        builder_inst.get_updates_write_timeout.return_value = builder_inst
        builder_inst.connection_pool_size.return_value = builder_inst
        builder_inst.socket_options.return_value = builder_inst
        builder_inst.get_updates_socket_options.return_value = builder_inst
        builder_inst.proxy.return_value = builder_inst
        builder_inst.get_updates_proxy.return_value = builder_inst
        builder_inst.build.return_value = mock_app

        bot = TelegramBot({})

        with pytest.raises(InvalidToken):
            await bot.start()

    @pytest.mark.asyncio
    async def test_stop_event_clean_shutdown(self):
        """Verify calling stop() sets _stop_event and marks running as False."""
        bot = TelegramBot({})
        bot._is_running = True
        assert bot._stop_event.is_set() is False

        await bot.stop()
        assert bot._is_running is False
        assert bot._stop_event.is_set() is True
