from __future__ import annotations

import asyncio
import io
import logging
import os
import socket
import time
from datetime import datetime, timedelta, timezone
from pathlib import Path
from types import SimpleNamespace
from unittest.mock import AsyncMock, MagicMock, patch

import pytest
from telegram.error import Conflict, InvalidToken, NetworkError, RetryAfter, TimedOut

from monika.interfaces.telegram.controllers import common, lifecycle, media, media_vision, outbound


@pytest.mark.asyncio
async def test_controllers_common_all_branches() -> None:
    # _BoundedChatAgentsDict
    agents = common._BoundedChatAgentsDict(maxsize=2)
    agents["a"] = 1
    agents["b"] = 2
    assert agents["a"] == 1  # __getitem__ move_to_end
    assert agents.get("b") == 2
    assert agents.get("missing", "def") == "def"
    agents["a"] = 10  # overwrite existing key
    agents["c"] = 3  # evict LRU ("b")
    assert "b" not in agents and agents["a"] == 10 and agents["c"] == 3

    # _BoundedTTLDict
    ttl = common._BoundedTTLDict(maxsize=2, default_ttl_s=10.0)
    ttl["k_exp_prune"] = {"v": 0, "expires": time.time() - 5.0}
    ttl["k_trig"] = {"v": 0}  # triggers prune_expired removing k_exp_prune (lines 61-62)
    assert "k_exp_prune" not in ttl
    ttl.pop("k_trig")
    ttl["k1"] = {"v": 1, "expires": time.time() - 1.0}  # already expired
    assert ttl.get("k1") is None  # expired get pops
    ttl["k2"] = {"v": 2}
    ttl["k2"] = {"v": 22}  # overwrite existing
    ttl["k3"] = {"v": 3}
    ttl["k4"] = {"v": 4}  # evict LRU k2
    assert "k2" not in ttl
    assert ttl.get("k3") == {"v": 3}
    assert ttl.get("missing", "x") == "x"
    assert ttl.pop("k3") == {"v": 3}
    assert ttl.pop("missing", None) is None

    # track_task on bot without _background_tasks + task raising exception + cancelled task
    bot_no_bg = SimpleNamespace()

    async def _fail() -> None:
        raise RuntimeError("bg fail")

    t_fail = common.track_task(bot_no_bg, asyncio.create_task(_fail()))
    await asyncio.sleep(0.02)
    assert t_fail not in bot_no_bg._background_tasks

    async def _wait() -> None:
        await asyncio.sleep(10)

    t_ccl = common.track_task(bot_no_bg, asyncio.create_task(_wait()))
    t_ccl.cancel()
    try:
        await t_ccl
    except asyncio.CancelledError:
        pass

    # store_nonce + consume_nonce
    bot_n = SimpleNamespace()
    assert common.consume_nonce(bot_n, "", 1)[0] is False
    n = common.store_nonce(bot_n, user_id=10, payload={"act": "x"}, ttl_seconds=60.0)
    assert common.consume_nonce(bot_n, "nope", 10)[0] is False
    assert common.consume_nonce(bot_n, n, 99)[0] is False  # wrong user
    ok, stored, _ = common.consume_nonce(bot_n, n, 10)
    assert ok is True and stored == {"act": "x", "user_id": 10, "expires": stored["expires"]}
    # Expired entry with numeric/expired dict
    bot_n._active_nonces["exp_n"] = 1.0
    bot_n._active_nonces._expiries["exp_n"] = time.time() + 100
    assert common.consume_nonce(bot_n, "exp_n", 10)[0] is False

    # check_authorized_and_admin & authorized_admin_only
    bot_auth = SimpleNamespace(
        _is_authorized=lambda u: getattr(u, "auth", False),
        _is_admin=lambda u: getattr(u, "adm", False),
        _reject_unauthorized=AsyncMock(),
        _reject_non_admin=AsyncMock(),
    )
    assert await common.check_authorized_and_admin(bot_auth, SimpleNamespace(auth=False, adm=False)) is False
    assert await common.check_authorized_and_admin(bot_auth, SimpleNamespace(auth=True, adm=False)) is False
    assert await common.check_authorized_and_admin(bot_auth, SimpleNamespace(auth=True, adm=True)) is True

    @common.authorized_admin_only
    async def _fn(b, u, c):
        return "ran"

    assert await _fn(bot_auth, SimpleNamespace(message=None), None) is None
    assert await _fn(bot_auth, SimpleNamespace(message="m", auth=False, adm=False), None) is None
    assert await _fn(bot_auth, SimpleNamespace(message="m", auth=True, adm=True), None) == "ran"


@pytest.mark.asyncio
async def test_controllers_lifecycle_all_branches(monkeypatch: pytest.MonkeyPatch) -> None:
    log = logging.getLogger("test.lifecycle")
    flt = lifecycle.IgnoreNetworkErrorFilter()
    assert flt.filter(logging.LogRecord("x", logging.INFO, "", 0, "ok", (), None)) is True
    assert (
        flt.filter(logging.LogRecord("x", logging.ERROR, "", 0, "err", (), (NetworkError, NetworkError("x"), None)))
        is False
    )
    assert (
        flt.filter(logging.LogRecord("x", logging.ERROR, "", 0, "err", (), (ValueError, ValueError("other"), None)))
        is True
    )

    # _PollingBotProxy
    real_bot = SimpleNamespace(get_updates=AsyncMock(return_value=["u1"]), other_attr="val")
    proxy = lifecycle._PollingBotProxy(real_bot, on_poll_success=MagicMock(side_effect=RuntimeError("cb err")))
    assert await proxy.get_updates() == ["u1"]
    assert proxy.other_attr == "val"
    proxy_no_cb = lifecycle._PollingBotProxy(real_bot, on_poll_success=None)
    assert await proxy_no_cb.get_updates() == ["u1"]

    # build_ptb_application with proxy, missing TCP_KEEP* attrs, and no _register_handlers
    monkeypatch.setenv("TELEGRAM_PROXY", "http://127.0.0.1:8888")
    fake_app = MagicMock()
    fake_app.updater = SimpleNamespace(bot=MagicMock())
    fake_builder = MagicMock()
    for m in (
        "token",
        "connect_timeout",
        "read_timeout",
        "write_timeout",
        "pool_timeout",
        "get_updates_connect_timeout",
        "get_updates_read_timeout",
        "get_updates_write_timeout",
        "connection_pool_size",
        "socket_options",
        "get_updates_socket_options",
        "proxy",
        "get_updates_proxy",
    ):
        getattr(fake_builder, m).return_value = fake_builder
    fake_builder.build.return_value = fake_app

    bot_obj = SimpleNamespace(
        token="123:ABC",
        settings={"telegram": {}},
        _on_poll_success=MagicMock(),
        _on_any_update=AsyncMock(),
        _handle_callback=AsyncMock(),
        _handle_chat=AsyncMock(),
        _handle_photo=AsyncMock(),
        _handle_document=AsyncMock(),
        voice_handler=None,
        _handle_unknown_command=AsyncMock(),
        _on_telegram_error=AsyncMock(),
    )
    import monika.interfaces.telegram.bot as bot_mod

    with (
        patch.object(bot_mod, "ApplicationBuilder", return_value=fake_builder),
        patch.object(lifecycle.COMMAND_REGISTRY, "register_ptb_handlers") as m_reg,
        patch.object(
            lifecycle, "socket", SimpleNamespace(SOL_SOCKET=socket.SOL_SOCKET, SO_KEEPALIVE=socket.SO_KEEPALIVE)
        ),
    ):
        built = lifecycle.build_ptb_application(bot_obj)
        assert built is fake_app
        m_reg.assert_called_once()

    # build_ptb_application returning None (app is None)
    fake_builder.build.return_value = None
    with patch.object(bot_mod, "ApplicationBuilder", return_value=fake_builder):
        assert lifecycle.build_ptb_application(bot_obj) is None

    # build_ptb_application WITHOUT proxy, WITH _register_handlers and voice_handler
    monkeypatch.delenv("TELEGRAM_PROXY", raising=False)
    fake_builder.build.return_value = fake_app
    bot_obj._register_handlers = MagicMock()
    bot_obj.voice_handler = SimpleNamespace(handle_voice=AsyncMock())
    with patch.object(bot_mod, "ApplicationBuilder", return_value=fake_builder):
        assert lifecycle.build_ptb_application(bot_obj) is fake_app
        bot_obj._register_handlers.assert_called_once()

    # handle_telegram_error: None, Conflict, NetworkError (milestone & non-milestone), generic Exception
    bot_err = SimpleNamespace(_consecutive_network_errors=2)
    await lifecycle.handle_telegram_error(bot_err, None, log)
    with patch.object(lifecycle.asyncio, "sleep", new_callable=AsyncMock):
        await lifecycle.handle_telegram_error(bot_err, Conflict("dup"), log)
    await lifecycle.handle_telegram_error(bot_err, NetworkError("blip"), log)  # hits 3
    await lifecycle.handle_telegram_error(bot_err, TimedOut("t"), log)  # hits 4
    bot_err._consecutive_network_errors = 99
    await lifecycle.handle_telegram_error(bot_err, NetworkError("blip100"), log)  # >50 and %50==0
    await lifecycle.handle_telegram_error(bot_err, ValueError("unhandled"), log)

    # run_polling_lifecycle: no _app (no _stop_event)
    bot_no_app = SimpleNamespace(_app=None, _outbound_worker_task=None, _background_tasks=set())

    async def _stop_soon(b):
        await asyncio.sleep(0.01)
        b._stop_event.set()

    t_s = asyncio.create_task(_stop_soon(bot_no_app))
    await lifecycle.run_polling_lifecycle(bot_no_app, log)
    await t_s

    # run_polling_lifecycle: InvalidToken
    bot_bad_tok = SimpleNamespace(
        _app=SimpleNamespace(
            _initialized=True,
            running=True,
            updater=None,
            initialize=AsyncMock(side_effect=InvalidToken("bad")),
        ),
        _outbound_worker_task=None,
        _background_tasks=set(),
        _stop_event=asyncio.Event(),
    )
    bot_bad_tok._app._initialized = False
    with pytest.raises(InvalidToken):
        await lifecycle.run_polling_lifecycle(bot_bad_tok, log)

    # run_polling_lifecycle: NetworkError retry -> then success with set_my_commands error & error_cb
    calls = {"init": 0}

    async def _init_flaky():
        calls["init"] += 1
        if calls["init"] == 1:
            raise NetworkError("transient")

    updater_mock = SimpleNamespace(
        running=False,
        start_polling=AsyncMock(),
        stop=AsyncMock(),
    )
    app_ok = SimpleNamespace(
        _initialized=False,
        running=False,
        updater=updater_mock,
        initialize=AsyncMock(side_effect=_init_flaky),
        start=AsyncMock(),
        stop=AsyncMock(),
        shutdown=AsyncMock(side_effect=RuntimeError("shutdown err")),
        create_task=MagicMock(),
        process_error=AsyncMock(),
        bot=SimpleNamespace(set_my_commands=AsyncMock(side_effect=RuntimeError("cmd err"))),
    )
    bot_ok = SimpleNamespace(
        _app=app_ok,
        admin_chat_id=100,
        _is_running=False,
        _outbound_worker_task=None,
        _background_tasks=set(),
        _process_outbound_queue=AsyncMock(),
        _flush_offline_queue=AsyncMock(),
    )

    async def _stop_after_poll(*_a, **kwargs):
        cb = kwargs.get("error_callback")
        if cb:
            cb(RuntimeError("poll cb"))
        updater_mock.running = True
        app_ok.running = True
        asyncio.get_running_loop().call_later(0.03, bot_ok._stop_event.set)

    updater_mock.start_polling = AsyncMock(side_effect=_stop_after_poll)

    async def _fake_wait_for(coro, timeout=None):
        coro.close()
        raise asyncio.TimeoutError()

    with patch.object(lifecycle.asyncio, "wait_for", side_effect=_fake_wait_for):
        await lifecycle.run_polling_lifecycle(bot_ok, log)

    # run_polling_lifecycle: NetworkError when _stop_event already set + CancelledError
    bot_stop_mid = SimpleNamespace(
        _app=SimpleNamespace(
            _initialized=True,
            running=True,
            updater=SimpleNamespace(running=False, start_polling=AsyncMock(side_effect=NetworkError("down"))),
            shutdown=AsyncMock(),
        ),
        _stop_event=asyncio.Event(),
        _outbound_worker_task=None,
        _background_tasks=set(),
    )

    async def _start_poll_sets_stop(*_a, **_kw):
        bot_stop_mid._stop_event.set()
        raise NetworkError("stopped")

    bot_stop_mid._app.updater.start_polling = AsyncMock(side_effect=_start_poll_sets_stop)
    await lifecycle.run_polling_lifecycle(bot_stop_mid, log)

    # CancelledError during wait
    bot_cancel = SimpleNamespace(
        _app=SimpleNamespace(
            _initialized=True,
            running=True,
            updater=SimpleNamespace(running=True),
            bot=SimpleNamespace(set_my_commands=AsyncMock()),
            stop=AsyncMock(),
            shutdown=AsyncMock(),
        ),
        admin_chat_id=1,
        _is_running=False,
        _outbound_worker_task=None,
        _background_tasks=set(),
        _process_outbound_queue=AsyncMock(),
        _flush_offline_queue=AsyncMock(),
        _stop_event=SimpleNamespace(
            clear=MagicMock(),
            is_set=MagicMock(return_value=False),
            wait=AsyncMock(side_effect=asyncio.CancelledError()),
        ),
    )
    with pytest.raises(asyncio.CancelledError):
        await lifecycle.run_polling_lifecycle(bot_cancel, log)

    # cleanup_app_resources when updater already stopped / app not running
    await lifecycle.cleanup_app_resources(SimpleNamespace(_app=None), log)
    await lifecycle.cleanup_app_resources(
        SimpleNamespace(_app=SimpleNamespace(updater=None, running=False, shutdown=AsyncMock())), log
    )

    # run_polling_lifecycle: existing _stop_event on no-app, _stop_event already set on _app, _error_cb when bot._app is None
    ev_existing = asyncio.Event()
    ev_existing.set()
    await lifecycle.run_polling_lifecycle(
        SimpleNamespace(_app=None, _stop_event=ev_existing, _outbound_worker_task=None, _background_tasks=set()), log
    )
    bot_already_stopped = SimpleNamespace(
        _app=SimpleNamespace(
            updater=None, running=False, shutdown=AsyncMock(), bot=SimpleNamespace(set_my_commands=AsyncMock())
        ),
        _stop_event=SimpleNamespace(clear=MagicMock(), is_set=MagicMock(return_value=True), set=MagicMock()),
        admin_chat_id=None,
        _is_running=False,
        _outbound_worker_task=None,
        _background_tasks=set(),
        _process_outbound_queue=AsyncMock(),
        _flush_offline_queue=AsyncMock(),
    )
    await lifecycle.run_polling_lifecycle(bot_already_stopped, log)
    bot_ok_cb_none = SimpleNamespace(
        _app=SimpleNamespace(
            _initialized=True,
            running=True,
            updater=SimpleNamespace(running=False),
            bot=SimpleNamespace(set_my_commands=AsyncMock()),
            stop=AsyncMock(),
            shutdown=AsyncMock(),
        ),
        admin_chat_id=None,
        _is_running=False,
        _outbound_worker_task=None,
        _background_tasks=set(),
        _process_outbound_queue=AsyncMock(),
        _flush_offline_queue=AsyncMock(),
    )

    async def _poll_then_clear_app(*_a, **kw):
        bot_ok_cb_none._app = None
        kw["error_callback"](RuntimeError("late"))
        bot_ok_cb_none._stop_event.set()

    bot_ok_cb_none._app.updater.start_polling = AsyncMock(side_effect=_poll_then_clear_app)
    await lifecycle.run_polling_lifecycle(bot_ok_cb_none, log)


@pytest.mark.asyncio
async def test_controllers_outbound_all_branches(tmp_path: Path) -> None:
    offline_file = str(tmp_path / "offline.jsonl")
    # Sync helpers
    assert outbound._read_and_clear_offline_lines(offline_file) == []
    outbound._write_offline_line(offline_file, '{"text":"hi"}\n')
    assert outbound._read_and_clear_offline_lines(offline_file) == ['{"text":"hi"}']

    send_msg = AsyncMock()
    bot = SimpleNamespace(
        _is_running=True,
        _app=SimpleNamespace(bot=SimpleNamespace(send_message=send_msg)),
        admin_chat_id=100,
        _outbound_queue=asyncio.Queue(maxsize=10),
        _outbound_worker_task=None,
        _last_send_global=0.0,
        _last_send_per_chat={},
        _chat_flood_until={100: time.monotonic() + 0.05},
        _offline_queue_file=offline_file,
        _background_tasks=set(),
        _chunk_text=lambda t, **_kw: [t],
    )
    ctrl = outbound.OutboundDeliveryController(bot)

    # _deliver_queue_item: flood deferred non-critical
    orig_sleep = asyncio.sleep
    with patch.object(outbound.asyncio, "sleep", new_callable=AsyncMock):
        await ctrl._deliver_queue_item(
            {"chat_id": 100, "text": "hi", "is_critical": False}, NetworkError, RetryAfter, TimedOut
        )
        await orig_sleep(0.02)
        assert not bot._outbound_queue.empty()
        bot._outbound_queue.get_nowait()

    # _deliver_queue_item: RetryAfter(timedelta) critical vs non-critical, RetryAfter(bad)
    bot._chat_flood_until = {}
    delattr(bot, "_chat_flood_until")
    send_msg.side_effect = [
        RetryAfter(timedelta(seconds=0.02)),
        RetryAfter("bad_val"),  # type: ignore[arg-type]
    ]
    with patch.object(outbound.asyncio, "sleep", new_callable=AsyncMock):
        await ctrl._deliver_queue_item(
            {"chat_id": 100, "text": "crit", "is_critical": True}, NetworkError, RetryAfter, TimedOut
        )
        await ctrl._deliver_queue_item(
            {"chat_id": 100, "text": "noncrit", "is_critical": False}, NetworkError, RetryAfter, TimedOut
        )
        await asyncio.sleep(0.01)

    # _deliver_queue_item: TimedOut critical, non-critical retry <= 3 (and QueueFull), non-critical > 3
    bot._chat_flood_until = {}
    send_msg.side_effect = [
        TimedOut("t1"),
        NetworkError("n1"),
        NetworkError("n2"),
    ]
    with patch.object(outbound.asyncio, "sleep", new_callable=AsyncMock):
        await ctrl._deliver_queue_item(
            {"chat_id": 100, "text": "t", "is_critical": True}, NetworkError, RetryAfter, TimedOut
        )
        await ctrl._deliver_queue_item(
            {"chat_id": 100, "text": "n", "is_critical": False, "retry_count": 0}, NetworkError, RetryAfter, TimedOut
        )
        await ctrl._deliver_queue_item(
            {"chat_id": 100, "text": "n", "is_critical": False, "retry_count": 3}, NetworkError, RetryAfter, TimedOut
        )

    # QueueFull on NetworkError requeue
    bot._chat_flood_until = {}
    bot._outbound_queue = MagicMock()
    bot._outbound_queue.put = AsyncMock(side_effect=RuntimeError("q full"))
    send_msg.side_effect = NetworkError("n_qfull")
    with patch.object(outbound.asyncio, "sleep", new_callable=AsyncMock):
        await ctrl._deliver_queue_item(
            {"chat_id": 100, "text": "n", "is_critical": False, "retry_count": 0}, NetworkError, RetryAfter, TimedOut
        )

    # Entity parse error -> plain text retry succeeds, plain text retry fails (critical), other send error (critical)
    bot._chat_flood_until = {}
    send_msg.side_effect = [
        RuntimeError("Can't parse entities"),
        None,
        RuntimeError("Can't parse entities"),
        RuntimeError("plain fail"),
        RuntimeError("other err"),
    ]
    with patch.object(outbound.asyncio, "sleep", new_callable=AsyncMock):
        await ctrl._deliver_queue_item(
            {"chat_id": 100, "text": "<b>", "raw_text": "b", "is_critical": True}, NetworkError, RetryAfter, TimedOut
        )
        await ctrl._deliver_queue_item(
            {"chat_id": 100, "text": "<b>", "raw_text": "b", "is_critical": True}, NetworkError, RetryAfter, TimedOut
        )
        await ctrl._deliver_queue_item(
            {"chat_id": 100, "text": "x", "is_critical": True}, NetworkError, RetryAfter, TimedOut
        )

    # save_to_offline_buffer exception (directory path raises OSError on open)
    bot._offline_queue_file = str(tmp_path)
    ctrl.save_to_offline_buffer({"chat_id": 1, "text": "x"})
    bot._offline_queue_file = offline_file

    # flush_offline_queue with valid + corrupt JSON line + outer exception
    bot._outbound_queue = asyncio.Queue(maxsize=10)
    Path(offline_file).write_text('{"text":"ok"}\nnot-json\n', encoding="utf-8")
    await ctrl.flush_offline_queue()
    assert not bot._outbound_queue.empty()
    bot._offline_queue_file = str(tmp_path)
    await ctrl.flush_offline_queue()
    bot._offline_queue_file = offline_file

    # process_outbound_queue: get raises non-cancel Exception, then valid item, then CancelledError
    bot._outbound_queue = MagicMock()
    bot._outbound_queue.get = AsyncMock(
        side_effect=[RuntimeError("q err"), {"chat_id": None, "text": "x"}, asyncio.CancelledError()]
    )
    bot._outbound_queue.task_done = MagicMock()
    with patch.object(outbound.asyncio, "sleep", new_callable=AsyncMock):
        with pytest.raises(asyncio.CancelledError):
            await ctrl.process_outbound_queue()

    # send_notification branches: not running + critical -> offline buffer; queue full non-critical & critical; direct send error critical
    bot._is_running = False
    await ctrl.send_notification("RiskGate alert", is_critical=True)
    bot._is_running = True
    bot._outbound_worker_task = SimpleNamespace(done=lambda: False)
    bot._outbound_queue = MagicMock()
    bot._outbound_queue.put_nowait = MagicMock(side_effect=asyncio.QueueFull())
    await ctrl.send_notification("normal", is_critical=False)
    await ctrl.send_notification("RiskGate", is_critical=True, message_thread_id=5)

    # Direct send failure + _is_running becomes False mid-loop
    bot._outbound_worker_task = None
    send_msg.side_effect = RuntimeError("direct fail")
    await ctrl.send_notification("RiskGate", is_critical=True)
    bot._is_running = False
    await ctrl.send_notification("after stop")

    # request_fallback_consent: no app/admin, normal, and exception
    bot._is_running = True
    await outbound.OutboundDeliveryController(SimpleNamespace(_app=None, admin_chat_id=0)).request_fallback_consent(
        "p", asyncio.Event(), {}
    )
    send_msg.side_effect = [None, RuntimeError("consent err")]
    await ctrl.request_fallback_consent("p", asyncio.Event(), {})
    await ctrl.request_fallback_consent("p", asyncio.Event(), {})

    # Extra outbound branches:
    # - process_outbound_queue natural exit (_is_running flipped inside _deliver_queue_item via send_message)
    bot._is_running = True
    bot._chat_flood_until = {}
    bot._last_send_per_chat = {}
    bot._outbound_queue = asyncio.Queue(maxsize=10)
    bot._outbound_queue.put_nowait({"chat_id": None, "text": "x"})
    bot._outbound_queue.put_nowait({"chat_id": 100, "text": "x", "is_critical": False})
    bot._app = SimpleNamespace(
        bot=SimpleNamespace(send_message=AsyncMock(side_effect=lambda **_kw: setattr(bot, "_is_running", False)))
    )
    with patch.object(outbound.asyncio, "sleep", new_callable=AsyncMock):
        await ctrl.process_outbound_queue()
    bot._app = SimpleNamespace(bot=SimpleNamespace(send_message=send_msg))

    # - _delayed_put when _is_running=False, QueueFull, and CancelledError
    bot._is_running = False
    bot._chat_flood_until = {100: time.monotonic() + 0.05}
    with patch.object(outbound.asyncio, "sleep", new_callable=AsyncMock):
        await ctrl._deliver_queue_item(
            {"chat_id": 100, "text": "hi", "is_critical": False}, NetworkError, RetryAfter, TimedOut
        )
        await orig_sleep(0.01)

    bot._is_running = True
    bot._outbound_queue = MagicMock()
    bot._outbound_queue.put_nowait = MagicMock(side_effect=[asyncio.QueueFull(), None, None, None])
    bot._chat_flood_until = {100: time.monotonic() + 0.05}
    with patch.object(outbound.asyncio, "sleep", new_callable=AsyncMock):
        await ctrl._deliver_queue_item(
            {"chat_id": 100, "text": "hi", "is_critical": False}, NetworkError, RetryAfter, TimedOut
        )
        await orig_sleep(0.01)

    # - _delayed_put CancelledError
    bot._chat_flood_until = {100: time.monotonic() + 5.0}
    with patch.object(outbound.asyncio, "sleep", new_callable=AsyncMock, side_effect=asyncio.CancelledError()):
        await ctrl._deliver_queue_item(
            {"chat_id": 100, "text": "hi", "is_critical": False}, NetworkError, RetryAfter, TimedOut
        )
        await orig_sleep(0.01)

    # - chat_delta < 1.0 + normal send success updating _last_send_global & _last_send_per_chat (lines 106-108, 119-120)
    bot._chat_flood_until = {}
    bot._last_send_per_chat = {100: time.time()}
    send_msg.side_effect = None
    with patch.object(outbound.asyncio, "sleep", new_callable=AsyncMock):
        await ctrl._deliver_queue_item(
            {"chat_id": 100, "text": "ok", "is_critical": False}, NetworkError, RetryAfter, TimedOut
        )

    # - RetryAfter non-float retry_after (126-129), non-int chat_id (133->137), existing _chat_flood_until (134->136)
    class _BadRA(RetryAfter):
        retry_after = "not_a_num"  # type: ignore[assignment]

    ra_bad = _BadRA(1)
    send_msg.side_effect = [ra_bad, RetryAfter(1)]
    bot._chat_flood_until = {}
    with patch.object(outbound.asyncio, "sleep", new_callable=AsyncMock):
        await ctrl._deliver_queue_item(
            {"chat_id": "100", "text": "x", "is_critical": False}, NetworkError, RetryAfter, TimedOut
        )
        await ctrl._deliver_queue_item(
            {"chat_id": 100, "text": "x", "is_critical": False}, NetworkError, RetryAfter, TimedOut
        )
        await orig_sleep(0.01)

    # - plain text retry and other send error when bot._app is None & non-critical (169->exit, 181->exit, 185->exit)
    bot._chat_flood_until = {}
    send_msg.side_effect = [RuntimeError("Can't parse entities"), RuntimeError("other")]
    await ctrl._deliver_queue_item(
        {"chat_id": 100, "text": "x", "is_critical": False}, NetworkError, RetryAfter, TimedOut
    )
    await ctrl._deliver_queue_item(
        {"chat_id": 100, "text": "x", "is_critical": False}, NetworkError, RetryAfter, TimedOut
    )
    bot._app = SimpleNamespace(
        bot=SimpleNamespace(
            send_message=AsyncMock(side_effect=[RuntimeError("Can't parse entities"), RuntimeError("plain fail2")])
        )
    )
    await ctrl._deliver_queue_item(
        {"chat_id": 100, "text": "<b>", "raw_text": "b", "is_critical": False}, NetworkError, RetryAfter, TimedOut
    )
    bot._app = SimpleNamespace(
        bot=SimpleNamespace(send_message=AsyncMock(side_effect=RuntimeError("Can't parse entities")))
    )
    bot._app.bot.send_message = AsyncMock(side_effect=RuntimeError("Can't parse entities"))
    await ctrl._deliver_queue_item(
        {"chat_id": 100, "text": "<b>", "raw_text": "b", "is_critical": False}, NetworkError, RetryAfter, TimedOut
    )
    bot_no_app = SimpleNamespace(
        _is_running=True,
        _app=None,
        admin_chat_id=100,
        _outbound_queue=asyncio.Queue(),
        _outbound_worker_task=None,
        _last_send_global=0.0,
        _last_send_per_chat={},
        _offline_queue_file=offline_file,
        _background_tasks=set(),
        _chunk_text=lambda t, **_kw: [t],
    )
    bot._app = SimpleNamespace(
        bot=SimpleNamespace(send_message=AsyncMock(side_effect=RuntimeError("Can't parse entities")))
    )

    def _clear_app_on_first(**_kw):
        bot._app = None
        raise RuntimeError("Can't parse entities")

    bot._app.bot.send_message = AsyncMock(side_effect=_clear_app_on_first)
    await ctrl._deliver_queue_item(
        {"chat_id": 100, "text": "x", "is_critical": False}, NetworkError, RetryAfter, TimedOut
    )
    await outbound.OutboundDeliveryController(bot_no_app)._deliver_queue_item(
        {"chat_id": 100, "text": "x", "is_critical": False}, NetworkError, RetryAfter, TimedOut
    )

    # - flush_offline_queue empty (line 223) + send_notification _is_running False non-critical (275) + empty chunks (314->273 / loop exit)
    Path(offline_file).unlink(missing_ok=True)
    await ctrl.flush_offline_queue()
    bot._is_running = True
    bot._chunk_text = lambda t, **_kw: [t, t]
    bot._outbound_worker_task = None
    bot._app = SimpleNamespace(
        bot=SimpleNamespace(send_message=AsyncMock(side_effect=lambda **_kw: setattr(bot, "_is_running", False)))
    )
    await ctrl.send_notification("noncrit", is_critical=False)
    bot._is_running = True
    bot._app = SimpleNamespace(bot=SimpleNamespace(send_message=AsyncMock(side_effect=RuntimeError("fail direct"))))
    bot._chunk_text = lambda t, **_kw: [t]
    await ctrl.send_notification("noncrit fail", is_critical=False)


@pytest.mark.asyncio
async def test_controllers_media_and_vision_all_branches() -> None:
    # get_isolated_chat_agent: existing_scope, existing_dm, new agent
    bot = SimpleNamespace(
        settings={"telegram": {"streaming": False}},
        execution_service=None,
        _chat_agents={
            "scope1": SimpleNamespace(last_active=None),
            42: SimpleNamespace(last_active=None, is_admin=False),
        },
        topic_manager=SimpleNamespace(
            get_session_for_topic=AsyncMock(return_value=None),
            create_topic_session=AsyncMock(return_value="scope_new"),
        ),
        _is_authorized=lambda u: getattr(u, "auth", True),
        _is_admin=lambda u: getattr(u, "adm", False),
        _reject_unauthorized=AsyncMock(),
        _cmd_closeall=AsyncMock(),
        _chunk_text=lambda t: [t],
        _send_pending_confirmation=AsyncMock(),
        _monitor_pending_expiry=AsyncMock(),
        _background_tasks=set(),
        _router=SimpleNamespace(is_admin=lambda _u: False),
    )
    assert (
        media.MediaController.get_isolated_chat_agent(bot, user_id=1, session_scope="scope1", is_admin_user=False)
        is bot._chat_agents["scope1"]
    )
    assert (
        media.MediaController.get_isolated_chat_agent(bot, user_id=42, session_scope=None, is_admin_user=False)
        is bot._chat_agents[42]
    )
    with patch(
        "monika.interfaces.telegram.chat_agent.ChatAgent", return_value=SimpleNamespace(last_active=None, is_admin=True)
    ):
        ag_new = media.MediaController.get_isolated_chat_agent(
            bot, user_id=99, session_scope="scope_x", is_admin_user=True
        )
        assert ag_new.is_admin is True
        # Existing dm with is_admin=False while requesting is_admin_user=True -> falls through to dm:42:1 (lines 59, 61->71)
        bot._chat_agents[42] = SimpleNamespace(last_active=None, is_admin=False)
        ag_dm1 = media.MediaController.get_isolated_chat_agent(bot, user_id=42, session_scope=None, is_admin_user=True)
        ag_dm2 = media.MediaController.get_isolated_chat_agent(bot, user_id=42, session_scope=None, is_admin_user=True)
        assert ag_dm1 is ag_dm2

    # send_chunks: timeout retry success, timeout retry fail, non-timeout fallback
    msg_sc = SimpleNamespace(
        reply_text=AsyncMock(
            side_effect=[
                RuntimeError("timed out"),
                None,
                RuntimeError("timeout"),
                RuntimeError("retry fail"),
                RuntimeError("bad html"),
                None,
            ]
        )
    )
    await media.MediaController.send_chunks(bot, msg_sc, "a", 1)
    await media.MediaController.send_chunks(bot, msg_sc, "b", 1)
    await media.MediaController.send_chunks(bot, msg_sc, "c", 1)

    # send_agent_outputs: charts + files + error handling
    upd_out = SimpleNamespace(
        message=SimpleNamespace(
            reply_text=AsyncMock(),
            reply_photo=AsyncMock(side_effect=[None, RuntimeError("photo err")]),
            reply_document=AsyncMock(side_effect=[None, RuntimeError("doc err")]),
        )
    )
    ag_out = SimpleNamespace(
        pop_pending_charts=lambda: [b"c1", b"c2"],
        pop_pending_files=lambda: [("f1.txt", io.BytesIO(b"1")), ("f2.txt", io.BytesIO(b"2"))],
    )
    await media.MediaController.send_agent_outputs(
        bot, upd_out, ag_out, "", SimpleNamespace(action_id="a1", description="d"), 1
    )

    # handle_chat: no text, unauthorized, closeall intercept, loop guard block, stale eviction, lease+debouncer, direct, CancelledError, Exception, status_cb
    await media.MediaController.handle_chat(bot, SimpleNamespace(message=None), MagicMock())  # type: ignore[arg-type]
    await media.MediaController.handle_chat(
        bot, SimpleNamespace(message=SimpleNamespace(text="hi"), auth=False, effective_user=None), MagicMock()
    )  # type: ignore[arg-type]
    await media.MediaController.handle_chat(
        bot,
        SimpleNamespace(
            message=SimpleNamespace(text="tutup semua"),
            auth=True,
            effective_user=SimpleNamespace(id=1),
            effective_chat=None,
        ),
        MagicMock(),
    )  # type: ignore[arg-type]
    bot._cmd_closeall.assert_awaited_once()

    bot._loop_guard = SimpleNamespace(check_and_record=lambda *_a: (False, "spam"))
    m_lg = SimpleNamespace(text="hi", reply_text=AsyncMock())
    await media.MediaController.handle_chat(
        bot,
        SimpleNamespace(
            message=m_lg, auth=True, effective_user=SimpleNamespace(id=1), effective_chat=SimpleNamespace(id=1)
        ),
        MagicMock(),
    )  # type: ignore[arg-type]
    m_lg.reply_text.assert_awaited_once()

    # Stale eviction + topic_manager + _loop_guard allow + lease + debouncer + status_cb + CancelledError + Exception
    bot._loop_guard = SimpleNamespace(check_and_record=lambda *_a: (True, ""))
    bot._chat_agents["stale"] = SimpleNamespace(
        last_active=datetime.now(timezone.utc) - timedelta(hours=2), _session_approvals={}
    )
    fake_ag = SimpleNamespace(
        last_active=None,
        is_admin=False,
        was_last_turn_streamed=False,
        handle=AsyncMock(return_value=("reply", None)),
    )
    bot._chat_agents["scope_new"] = fake_ag

    class _LeaseCM:
        async def __aenter__(self):
            return None

        async def __aexit__(self, *_a):
            return False

    bot._stream_leases = SimpleNamespace(acquire_lease=MagicMock(return_value=_LeaseCM()))

    async def _submit_debouncer(_k, msg, fn):
        return await fn(msg)

    bot._message_debouncer = SimpleNamespace(submit=_submit_debouncer)

    async def _call_cbs(*_a, **kwargs):
        await kwargs["typing_callback"]()
        await kwargs["status_callback"]("step 1")
        await kwargs["status_callback"]("step 2")
        return "ok", None

    fake_ag.handle = AsyncMock(side_effect=_call_cbs)
    status_bubble = SimpleNamespace(edit_text=AsyncMock(), delete=AsyncMock(side_effect=RuntimeError("del err")))
    m_chat = SimpleNamespace(
        text="analisa",
        message_thread_id=10,
        chat=SimpleNamespace(send_action=AsyncMock(side_effect=[RuntimeError("action err"), None])),
        reply_text=AsyncMock(return_value=status_bubble),
    )
    upd_chat = SimpleNamespace(
        message=m_chat, auth=True, adm=False, effective_user=SimpleNamespace(id=1), effective_chat=SimpleNamespace(id=1)
    )
    await media.MediaController.handle_chat(bot, upd_chat, MagicMock())  # type: ignore[arg-type]
    assert "stale" not in bot._chat_agents
    assert m_chat.reply_text.await_count == 2
    assert status_bubble.edit_text.await_count == 1
    assert status_bubble.delete.await_count == 1

    # Existing topic session (152->157), loop_guard=None (132->138), sync send_action (170->175), chat_obj=None typing_cb (182->exit), status_cb edit failing & update.message=None (189->exit, 195-196)
    bot._loop_guard = None
    bot.topic_manager.get_session_for_topic = AsyncMock(return_value="scope1")
    fake_ag_s1 = SimpleNamespace(last_active=None, is_admin=False, was_last_turn_streamed=True, handle=AsyncMock())

    async def _call_cbs_status_fail(*_a, **kwargs):
        await kwargs["status_callback"]("step a")
        await kwargs["status_callback"]("step b")
        return "ignored_when_streamed", None

    fake_ag_s1.handle = AsyncMock(side_effect=_call_cbs_status_fail)
    bot._chat_agents["scope1"] = fake_ag_s1
    m_sync = SimpleNamespace(
        text="hi",
        message_thread_id=10,
        chat=SimpleNamespace(send_action=MagicMock(return_value=None)),
        reply_text=AsyncMock(
            return_value=SimpleNamespace(edit_text=AsyncMock(side_effect=RuntimeError("ed err")), delete=AsyncMock())
        ),
    )
    upd_sync = SimpleNamespace(
        message=m_sync, auth=True, adm=False, effective_user=SimpleNamespace(id=1), effective_chat=SimpleNamespace(id=1)
    )
    await media.MediaController.handle_chat(bot, upd_sync, MagicMock())  # type: ignore[arg-type]
    # chat=None typing_callback & status_callback when update.message becomes None
    m_no_chat = SimpleNamespace(text="hi2", message_thread_id=10, chat=None, reply_text=AsyncMock())

    async def _cb_no_chat(*_a, **kwargs):
        await kwargs["typing_callback"]()
        upd_nc.message = None
        await kwargs["status_callback"]("noop")
        return "ok", None

    fake_ag_s1.handle = AsyncMock(side_effect=_cb_no_chat)
    upd_nc = SimpleNamespace(
        message=m_no_chat,
        auth=True,
        adm=False,
        effective_user=SimpleNamespace(id=1),
        effective_chat=SimpleNamespace(id=1),
    )
    await media.MediaController.handle_chat(bot, upd_nc, MagicMock())  # type: ignore[arg-type]
    bot.topic_manager.get_session_for_topic = AsyncMock(return_value=None)

    # Non-debouncer direct slash + Exception + CancelledError
    bot._stream_leases = None
    m_slash = SimpleNamespace(text="/slash", message_thread_id=None, chat=None, reply_text=AsyncMock())
    fake_ag_dm = SimpleNamespace(
        last_active=None, is_admin=False, handle=AsyncMock(side_effect=RuntimeError("chat err"))
    )
    bot._chat_agents[1] = fake_ag_dm
    await media.MediaController.handle_chat(
        bot,
        SimpleNamespace(
            message=m_slash,
            auth=True,
            adm=False,
            effective_user=SimpleNamespace(id=1),
            effective_chat=SimpleNamespace(id=1),
        ),
        MagicMock(),
    )  # type: ignore[arg-type]

    fake_ag_dm.handle = AsyncMock(side_effect=asyncio.CancelledError())
    with pytest.raises(asyncio.CancelledError):
        await media.MediaController.handle_chat(
            bot,
            SimpleNamespace(
                message=m_slash,
                auth=True,
                adm=False,
                effective_user=SimpleNamespace(id=1),
                effective_chat=SimpleNamespace(id=1),
            ),
            MagicMock(),
        )  # type: ignore[arg-type]

    # send_pending_confirmation + resolve_action_agent (topic + chat_id + fallback loop + DB candidate)
    await media.MediaController.send_pending_confirmation(bot, SimpleNamespace(message=None), None, None)
    await media.MediaController.send_pending_confirmation(
        bot,
        SimpleNamespace(message=SimpleNamespace(reply_text=AsyncMock())),
        SimpleNamespace(action_id="x", description="d"),
        fake_ag,
    )
    await asyncio.sleep(0)

    q_res = SimpleNamespace(message=SimpleNamespace(message_thread_id=10, chat_id=1))
    # resolve_action_agent: topic_session hit (287), chat_id hit (290-291), dm hit (293), fallback miss->none, persisted None (314->317)
    bot.topic_manager.get_session_for_topic = AsyncMock(return_value="t_s")
    bot._chat_agents = {"t_s": SimpleNamespace(has_pending_action_in_memory=lambda aid: aid == "a_ts")}
    assert await media.MediaController.resolve_action_agent(bot, 1, "a_ts", q_res) is bot._chat_agents["t_s"]
    bot.topic_manager.get_session_for_topic = AsyncMock(return_value=None)
    bot._chat_agents = {"1:1:0": SimpleNamespace(has_pending_action_in_memory=lambda aid: aid == "a_cid")}
    assert await media.MediaController.resolve_action_agent(bot, 1, "a_cid", q_res) is bot._chat_agents["1:1:0"]
    bot._chat_agents = {"dm:1:0": SimpleNamespace(has_pending_action_in_memory=lambda aid: aid == "a_dm")}
    assert (
        await media.MediaController.resolve_action_agent(bot, 1, "a_dm", SimpleNamespace(message=None))
        is bot._chat_agents["dm:1:0"]
    )

    bot._chat_agents = {
        "miss": SimpleNamespace(has_pending_action_in_memory=lambda _aid: False),
        "other": SimpleNamespace(has_pending_action_in_memory=lambda aid: aid == "aid_hit"),
    }
    assert await media.MediaController.resolve_action_agent(bot, 1, "aid_hit", q_res) is bot._chat_agents["other"]

    cand_ag = SimpleNamespace(get_pending_action=AsyncMock(side_effect=[True, None]))
    bot._chat_agents = {"miss": SimpleNamespace(has_pending_action_in_memory=lambda _aid: False)}
    with patch("monika.interfaces.telegram.chat_agent.ChatAgent", return_value=cand_ag):
        assert await media.MediaController.resolve_action_agent(bot, 1, "aid_db", q_res) is cand_ag
        bot._chat_agents = {}
        assert await media.MediaController.resolve_action_agent(bot, 1, "aid_none", q_res) is None

    # MediaController.handle_photo & handle_document & media_vision edge branches
    await media.MediaController.handle_photo(bot, SimpleNamespace(message=None), MagicMock())  # type: ignore[arg-type]
    await media.MediaController.handle_document(bot, SimpleNamespace(message=None), MagicMock())  # type: ignore[arg-type]
    fake_pdf = SimpleNamespace(
        pages=[SimpleNamespace(extract_text=lambda: "Page 1"), SimpleNamespace(extract_text=lambda: "   ")]
    )
    with patch("pypdf.PdfReader", return_value=fake_pdf):
        txt, cnt = media_vision._extract_pdf_pages_sync(b"%PDF")
        assert "[Halaman 1]" in txt and cnt == 2

    await media_vision.handle_photo_message(bot, SimpleNamespace(message=None), MagicMock(), media.MediaController)  # type: ignore[arg-type]
    await media_vision.handle_photo_message(
        bot,
        SimpleNamespace(message=SimpleNamespace(photo=[1]), auth=False, effective_user=None),
        MagicMock(),
        media.MediaController,
    )  # type: ignore[arg-type]

    photo_file = SimpleNamespace(download_to_memory=AsyncMock(side_effect=lambda b: b.write(b"img")))

    async def _ph_cb(*_a, **kw):
        await kw["typing_callback"]()
        return "ok", None

    m_photo = SimpleNamespace(
        photo=[SimpleNamespace(get_file=AsyncMock(return_value=photo_file))],
        caption="check",
        message_thread_id=10,
        chat=SimpleNamespace(send_action=AsyncMock(side_effect=RuntimeError("act"))),
        reply_text=AsyncMock(),
    )
    bot._chat_agents = {
        "scope_new": SimpleNamespace(
            last_active=None,
            is_admin=False,
            handle=AsyncMock(side_effect=[_ph_cb, RuntimeError("ph err"), asyncio.CancelledError()]),
        )
    }
    upd_ph = SimpleNamespace(
        message=m_photo,
        auth=True,
        adm=False,
        effective_user=SimpleNamespace(id=1),
        effective_chat=SimpleNamespace(id=1),
    )
    await media_vision.handle_photo_message(bot, upd_ph, MagicMock(), media.MediaController)  # type: ignore[arg-type]
    await media_vision.handle_photo_message(bot, upd_ph, MagicMock(), media.MediaController)  # type: ignore[arg-type]
    with pytest.raises(asyncio.CancelledError):
        await media_vision.handle_photo_message(bot, upd_ph, MagicMock(), media.MediaController)  # type: ignore[arg-type]

    # photo with existing topic_manager hit, no topic_manager/thread_id, sync send_action, chat=None
    bot.topic_manager.get_session_for_topic = AsyncMock(return_value="scope_new")
    m_ph_sync = SimpleNamespace(
        photo=[SimpleNamespace(get_file=AsyncMock(return_value=photo_file))],
        caption="c",
        message_thread_id=None,
        chat=SimpleNamespace(send_action=MagicMock()),
        reply_text=AsyncMock(),
    )
    with patch.object(media.MediaController, "get_isolated_chat_agent", return_value=SimpleNamespace(handle=_ph_cb)):
        await media_vision.handle_photo_message(
            bot,
            SimpleNamespace(
                message=m_ph_sync,
                auth=True,
                adm=False,
                effective_user=SimpleNamespace(id=1),
                effective_chat=SimpleNamespace(id=1),
            ),
            MagicMock(),
            media.MediaController,
        )  # type: ignore[arg-type]
        m_ph_sync.message_thread_id = 10
        await media_vision.handle_photo_message(
            bot,
            SimpleNamespace(
                message=m_ph_sync,
                auth=True,
                adm=False,
                effective_user=SimpleNamespace(id=1),
                effective_chat=SimpleNamespace(id=1),
            ),
            MagicMock(),
            media.MediaController,
        )  # type: ignore[arg-type]
        m_ph_none = SimpleNamespace(
            photo=[SimpleNamespace(get_file=AsyncMock(return_value=photo_file))],
            caption="c",
            message_thread_id=None,
            chat=None,
            reply_text=AsyncMock(),
        )
        await media_vision.handle_photo_message(
            bot,
            SimpleNamespace(
                message=m_ph_none,
                auth=True,
                adm=False,
                effective_user=SimpleNamespace(id=1),
                effective_chat=SimpleNamespace(id=1),
            ),
            MagicMock(),
            media.MediaController,
        )  # type: ignore[arg-type]
    bot.topic_manager.get_session_for_topic = AsyncMock(return_value=None)

    # handle_document_message
    await media_vision.handle_document_message(bot, SimpleNamespace(message=None), MagicMock(), media.MediaController)  # type: ignore[arg-type]
    await media_vision.handle_document_message(
        bot,
        SimpleNamespace(message=SimpleNamespace(document=MagicMock()), auth=False, effective_user=None),
        MagicMock(),
        media.MediaController,
    )  # type: ignore[arg-type]

    m_non_pdf = SimpleNamespace(
        document=SimpleNamespace(file_name="a.txt", mime_type="text/plain"), caption="", reply_text=AsyncMock()
    )
    await media_vision.handle_document_message(
        bot,
        SimpleNamespace(
            message=m_non_pdf, auth=True, effective_user=SimpleNamespace(id=1), effective_chat=SimpleNamespace(id=1)
        ),
        MagicMock(),
        media.MediaController,
    )  # type: ignore[arg-type]

    doc_file = SimpleNamespace(download_to_memory=AsyncMock(side_effect=lambda b: b.write(b"pdf")))
    m_pdf = SimpleNamespace(
        document=SimpleNamespace(
            file_name="r.pdf", mime_type="application/pdf", get_file=AsyncMock(return_value=doc_file)
        ),
        caption="ringkas",
        message_thread_id=None,
        chat=SimpleNamespace(send_action=AsyncMock(side_effect=RuntimeError("act"))),
        reply_text=AsyncMock(),
    )
    upd_pdf = SimpleNamespace(
        message=m_pdf, auth=True, adm=False, effective_user=SimpleNamespace(id=1), effective_chat=SimpleNamespace(id=1)
    )
    with patch(
        "pypdf.PdfReader",
        side_effect=[
            SimpleNamespace(pages=[SimpleNamespace(extract_text=lambda: "   ")]),
            SimpleNamespace(pages=[SimpleNamespace(extract_text=lambda: "isi pdf")]),
            SimpleNamespace(pages=[SimpleNamespace(extract_text=lambda: "isi pdf")]),
            SimpleNamespace(pages=[SimpleNamespace(extract_text=lambda: "isi pdf")]),
            SimpleNamespace(pages=[SimpleNamespace(extract_text=lambda: "isi pdf")]),
            SimpleNamespace(pages=[SimpleNamespace(extract_text=lambda: "isi pdf")]),
        ],
    ):
        await media_vision.handle_document_message(bot, upd_pdf, MagicMock(), media.MediaController)  # type: ignore[arg-type]
        bot._chat_agents = {
            "scope_new": SimpleNamespace(last_active=None, is_admin=False, handle=AsyncMock(return_value=("ok", None)))
        }
        m_pdf.message_thread_id = 10
        with patch.object(
            media.MediaController, "get_isolated_chat_agent", return_value=SimpleNamespace(handle=_ph_cb)
        ):
            await media_vision.handle_document_message(bot, upd_pdf, MagicMock(), media.MediaController)  # type: ignore[arg-type]
        m_pdf_sync = SimpleNamespace(
            document=m_pdf.document,
            caption="",
            message_thread_id=None,
            chat=SimpleNamespace(send_action=MagicMock()),
            reply_text=AsyncMock(),
        )
        m_pdf_none = SimpleNamespace(
            document=m_pdf.document, caption="", message_thread_id=None, chat=None, reply_text=AsyncMock()
        )
        with patch.object(
            media.MediaController, "get_isolated_chat_agent", return_value=SimpleNamespace(handle=_ph_cb)
        ):
            await media_vision.handle_document_message(
                bot,
                SimpleNamespace(
                    message=m_pdf_sync,
                    auth=True,
                    adm=False,
                    effective_user=SimpleNamespace(id=1),
                    effective_chat=SimpleNamespace(id=1),
                ),
                MagicMock(),
                media.MediaController,
            )  # type: ignore[arg-type]
            await media_vision.handle_document_message(
                bot,
                SimpleNamespace(
                    message=m_pdf_none,
                    auth=True,
                    adm=False,
                    effective_user=SimpleNamespace(id=1),
                    effective_chat=SimpleNamespace(id=1),
                ),
                MagicMock(),
                media.MediaController,
            )  # type: ignore[arg-type]
        m_pdf.caption = ""
        with patch.object(
            media.MediaController,
            "get_isolated_chat_agent",
            return_value=SimpleNamespace(handle=AsyncMock(side_effect=RuntimeError("pdf err"))),
        ):
            await media_vision.handle_document_message(bot, upd_pdf, MagicMock(), media.MediaController)  # type: ignore[arg-type]
        with patch.object(
            media.MediaController,
            "get_isolated_chat_agent",
            return_value=SimpleNamespace(handle=AsyncMock(side_effect=asyncio.CancelledError())),
        ):
            with pytest.raises(asyncio.CancelledError):
                await media_vision.handle_document_message(bot, upd_pdf, MagicMock(), media.MediaController)  # type: ignore[arg-type]
