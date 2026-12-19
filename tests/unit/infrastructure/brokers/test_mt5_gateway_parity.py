"""Tests for 19-method MT5 split gateway parity, fail-closed security, idempotency, and EA relay."""

from __future__ import annotations

import asyncio
import inspect
import json
import runpy
import socket
import sys
import time
from datetime import date, datetime, timezone
from decimal import Decimal
from pathlib import Path
from typing import Any, Dict, Optional

import aiohttp
import httpx
import pytest
from fastapi import HTTPException

from monika.domain.execution.broker_plugin import OrderRequest
from monika.infrastructure.brokers import mt5_gateway_server as gw_srv_mod
from monika.infrastructure.brokers.broker_adapter import BrokerAdapter
from monika.infrastructure.brokers.ea_bridge.heartbeat_writer import HeartbeatManager
from monika.infrastructure.brokers.mt5_gateway_server import (
    GatewayIdempotencyCache,
    MT5ExecutionGatewayServer,
    MT5GatewayConfigError,
    build_gateway_bind_sockets,
    create_gateway_app,
    main as gateway_main,
    resolve_gateway_bind_hosts,
    validate_gateway_auth_token,
    validate_gateway_bind_host,
)
from monika.infrastructure.brokers.mt5_remote_gateway_adapter import MT5RemoteGatewayAdapter
from monika.infrastructure.brokers.simulated_broker_adapter import SimulatedBrokerAdapter
from monika.infrastructure.network.http_client_factory import HttpClientFactory

VALID_TOKEN = "split_gateway_secret_token_2026_prod"


class _StubSecret:
    def __init__(self, value: str) -> None:
        self._value = value

    def get_secret_value(self) -> str:
        return self._value


class _AsgiResponseAdapter:
    """Wrap httpx.Response as aiohttp-compatible async context manager."""

    def __init__(self, resp: httpx.Response) -> None:
        self._resp = resp
        self.status = resp.status_code

    async def json(self) -> Any:
        return self._resp.json()

    async def text(self) -> str:
        return self._resp.text

    async def __aenter__(self) -> "_AsgiResponseAdapter":
        return self

    async def __aexit__(self, *args: Any) -> None:
        return None


class _AsgiClientSession:
    """In-process aiohttp.ClientSession stand-in backed by httpx.ASGITransport."""

    def __init__(self, app: Any) -> None:
        self._client = httpx.AsyncClient(
            transport=httpx.ASGITransport(app=app),
            base_url="http://127.0.0.1:8080",
        )

    def _call(self, method: str, url: str, **kwargs: Any) -> Any:
        rel_path = url.replace("http://127.0.0.1:8080", "") or "/"
        req_kwargs: Dict[str, Any] = {
            "headers": kwargs.get("headers") or {},
        }
        if "json" in kwargs and kwargs["json"] is not None:
            req_kwargs["json"] = kwargs["json"]
        if "params" in kwargs and kwargs["params"] is not None:
            req_kwargs["params"] = kwargs["params"]

        async def _exec() -> _AsgiResponseAdapter:
            resp = await self._client.request(method, rel_path, **req_kwargs)
            return _AsgiResponseAdapter(resp)

        class _Ctx:
            def __init__(self) -> None:
                self._inner: Optional[_AsgiResponseAdapter] = None

            async def __aenter__(self) -> _AsgiResponseAdapter:
                self._inner = await _exec()
                return self._inner

            async def __aexit__(self, *args: Any) -> None:
                return None

        return _Ctx()

    def get(self, url: str, **kwargs: Any) -> Any:
        return self._call("GET", url, **kwargs)

    def post(self, url: str, **kwargs: Any) -> Any:
        return self._call("POST", url, **kwargs)

    def delete(self, url: str, **kwargs: Any) -> Any:
        return self._call("DELETE", url, **kwargs)

    def patch(self, url: str, **kwargs: Any) -> Any:
        return self._call("PATCH", url, **kwargs)

    async def aclose(self) -> None:
        await self._client.aclose()


class _StaticResponse:
    def __init__(self, status: int, *, json_val: Any = None, json_exc: Optional[Exception] = None, text_val: str = ""):
        self.status = status
        self._json_val = json_val
        self._json_exc = json_exc
        self._text_val = text_val

    async def json(self) -> Any:
        if self._json_exc is not None:
            raise self._json_exc
        return self._json_val

    async def text(self) -> str:
        return self._text_val

    async def __aenter__(self) -> "_StaticResponse":
        return self

    async def __aexit__(self, *args: Any) -> None:
        return None


class _StaticSession:
    def __init__(self, handler: Any) -> None:
        self._handler = handler

    def get(self, url: str, **kwargs: Any) -> Any:
        return self._handler("GET", url, **kwargs)

    def post(self, url: str, **kwargs: Any) -> Any:
        return self._handler("POST", url, **kwargs)

    def delete(self, url: str, **kwargs: Any) -> Any:
        return self._handler("DELETE", url, **kwargs)

    def patch(self, url: str, **kwargs: Any) -> Any:
        return self._handler("PATCH", url, **kwargs)


class _RichStubBroker(BrokerAdapter):
    """Stub broker covering all 19 BrokerAdapter methods, errors, delays, and edge payloads."""

    def __init__(self) -> None:
        self.connected = True
        self.delay_seconds = 0.0
        self.submit_calls = 0
        self.raise_on_submit: Optional[Exception] = None
        self.mode: str = "normal"
        self.modified_orders: list[dict[str, Any]] = []
        self.closed_all_comments: list[str] = []

    async def _maybe_delay_or_mode(self) -> None:
        if self.delay_seconds > 0.0:
            await asyncio.sleep(self.delay_seconds)

    async def ensure_connected(self) -> bool:
        await self._maybe_delay_or_mode()
        return self.connected

    async def is_connected(self) -> bool:
        return self.connected

    async def get_tick(self, symbol: str) -> Any:
        await self._maybe_delay_or_mode()
        if self.mode == "bad_type":
            return "not-a-dict"
        if self.mode == "error":
            return {"symbol": symbol, "error": "Feed offline"}
        return {"symbol": symbol, "bid": 1.1000, "ask": 1.1002, "last": 1.1001, "spread": 0.0002}

    async def get_spread(self, symbol: str) -> Any:
        if self.mode == "bad_type":
            return []
        if self.mode == "error":
            return {"symbol": symbol, "error": "Spread offline"}
        return {
            "symbol": symbol,
            "spread_points": 2.0,
            "spread": 2.0,
            "bid": 1.1000,
            "ask": 1.1002,
            "spread_cost": 0.0002,
        }

    async def get_quote(self, symbol: str) -> Any:
        if self.mode == "bad_type":
            return None
        if self.mode == "error":
            return {"symbol": symbol, "error": "Quote offline"}
        return {"symbol": symbol, "bid": 1.1000, "ask": 1.1002, "last": 1.1001}

    async def get_bars(self, symbol: str, timeframe: str = "H1", count: int = 100) -> Any:
        if self.mode == "bad_type":
            return {"bad": 1}

        class _FakeFrame:
            def to_dict(self, orient: str = "records") -> list[dict[str, Any]]:
                assert orient == "records"
                return [{"symbol": symbol, "timeframe": timeframe, "count": count, "close": 1.101}]

        return _FakeFrame()

    async def get_order_book(self, symbol: str) -> Any:
        if symbol == "JSON_TYPES":

            class _NumpyLike:
                def item(self) -> float:
                    return 3.14

            class _CustomObj:
                def __str__(self) -> str:
                    return "custom_repr"

            return {
                "none": None,
                "flag": True,
                "nan": float("nan"),
                "dec": Decimal("12.34"),
                "dec_nan": Decimal("NaN"),
                "naive_dt": datetime(2026, 12, 9, 10, 0, 0),
                "date": date(2026, 12, 9),
                "tuple": (1, _NumpyLike(), _CustomObj()),
            }
        if self.mode == "bad_type":
            return ["invalid"]
        return {"symbol": symbol, "bids": [[1.1000, 10.0]], "asks": [[1.1002, 12.0]]}

    async def submit_order(self, order: Any, **kwargs: Any) -> Any:
        await self._maybe_delay_or_mode()
        self.submit_calls += 1
        if self.raise_on_submit is not None:
            raise self.raise_on_submit
        if self.mode == "bad_type":
            return "not-a-dict"
        if self.mode == "reject":
            return {"success": False, "error": "Insufficient margin"}
        return {
            "success": True,
            "ticket": 1000 + self.submit_calls,
            "symbol": order.symbol,
            "comment": kwargs.get("comment", ""),
        }

    async def cancel_order(self, client_order_id: str) -> bool:
        return client_order_id != "missing"

    async def modify_pending_order(
        self,
        ticket_or_id: Any,
        *,
        price: Optional[float] = None,
        sl: Optional[float] = None,
        tp: Optional[float] = None,
        expiration_utc: Optional[Any] = None,
    ) -> Any:
        if self.mode == "bad_type":
            return []
        rec = {"id": ticket_or_id, "price": price, "sl": sl, "tp": tp, "expiration_utc": expiration_utc}
        self.modified_orders.append(rec)
        return {"success": True, **rec}

    async def get_orders(self, symbol: Optional[str] = None) -> Any:
        if self.mode == "bad_type":
            return {"bad": True}
        return [{"ticket": 55, "symbol": symbol or "EURUSD"}]

    async def get_positions(self) -> Any:
        if self.mode == "bad_type":
            return "bad"
        return [{"ticket": 77, "symbol": "EURUSD"}, {"ticket": 78, "symbol": "XAUUSD"}]

    async def get_open_positions(self, symbol: Optional[str] = None) -> Any:
        if self.mode == "bad_type":
            return "bad"
        all_pos = await self.get_positions()
        return [p for p in all_pos if not symbol or p["symbol"] == symbol]

    async def get_account_info(self) -> Any:
        if self.mode == "bad_type":
            return {}
        return {
            "balance": Decimal("10000.50"),
            "equity": 10050.25,
            "margin": 100.0,
            "free_margin": 9950.25,
            "leverage": 100.0,
        }

    async def close_position(self, ticket: int, lots: Optional[float] = None) -> Any:
        if self.mode == "bad_type":
            return []
        return {"success": True, "ticket": ticket, "lots": lots, "price": 1.105, "pnl": 25.0}

    async def close_all_positions(self, comment: str = "KillSwitch") -> Any:
        self.closed_all_comments.append(comment)
        if self.mode == "bad_type":
            return "bad"
        return {"closed": 2, "failed": 0, "total": 2, "errors": [], "comment": comment}

    async def get_deal_history(
        self,
        ticket: Optional[int] = None,
        symbol: Optional[str] = None,
        date_from: Any = None,
        date_to: Any = None,
        as_dicts: bool = False,
    ) -> Any:
        _ = (date_from, date_to, as_dicts)
        if self.mode == "bad_type":
            return {}
        return [{"ticket": ticket or 1, "symbol": symbol or "EURUSD", "profit": 15.0}]

    async def get_order_history(
        self,
        ticket: Optional[int] = None,
        symbol: Optional[str] = None,
        date_from: Any = None,
        date_to: Any = None,
        as_dicts: bool = False,
    ) -> Any:
        _ = (date_from, date_to, as_dicts)
        if self.mode == "bad_type":
            return {}
        return [{"ticket": ticket or 2, "symbol": symbol or "EURUSD", "state": "filled"}]


def _install_asgi_session(monkeypatch: pytest.MonkeyPatch, app: Any) -> _AsgiClientSession:
    session = _AsgiClientSession(app)

    class _Factory:
        async def get_session(self) -> Any:
            return session

    monkeypatch.setattr(HttpClientFactory, "get_instance", staticmethod(lambda: _Factory()))
    return session


def _install_static_session(monkeypatch: pytest.MonkeyPatch, session: _StaticSession) -> None:
    class _Factory:
        async def get_session(self) -> Any:
            return session

    monkeypatch.setattr(HttpClientFactory, "get_instance", staticmethod(lambda: _Factory()))


def test_19_method_broker_adapter_parity_and_fail_closed_init() -> None:
    """MT5RemoteGatewayAdapter explicitly overrides every public BrokerAdapter method and starts disconnected."""
    base_async_methods = {
        name
        for name, member in inspect.getmembers(BrokerAdapter, predicate=inspect.isfunction)
        if not name.startswith("_") and inspect.iscoroutinefunction(member)
    }
    assert len(base_async_methods) == 19
    for method_name in base_async_methods:
        assert method_name in MT5RemoteGatewayAdapter.__dict__, (
            f"MT5RemoteGatewayAdapter missing explicit override for BrokerAdapter.{method_name}"
        )

    adapter = MT5RemoteGatewayAdapter(api_token=_StubSecret(VALID_TOKEN))
    assert adapter.api_token == VALID_TOKEN
    assert asyncio.run(adapter.is_connected()) is False


def test_gateway_security_bind_host_token_and_socket_helpers(monkeypatch: pytest.MonkeyPatch) -> None:
    """Fail-closed validation rejects weak/placeholder tokens, 0.0.0.0, public/LAN IPs, and bad ports."""
    for bad_token in (None, "", "short", "your_remote_gateway_auth_token"):
        with pytest.raises(MT5GatewayConfigError):
            validate_gateway_auth_token(bad_token)
    assert validate_gateway_auth_token(f"  {VALID_TOKEN}  ") == VALID_TOKEN

    for bad_host in ("", "0.0.0.0", "::", "*", "not_an_ip", "8.8.8.8", "192.168.1.25"):
        with pytest.raises(MT5GatewayConfigError):
            validate_gateway_bind_host(bad_host)

    assert validate_gateway_bind_host("localhost") == "localhost"
    assert validate_gateway_bind_host("[::1]") == "::1"
    assert validate_gateway_bind_host("100.64.12.34") == "100.64.12.34"
    assert validate_gateway_bind_host("fd7a:115c:a1e0::1") == "fd7a:115c:a1e0::1"

    monkeypatch.setattr(gw_srv_mod, "probe_tailscale", lambda: (True, True, "100.100.10.5", "https://node.ts.net"))
    hosts = resolve_gateway_bind_hosts(
        "127.0.0.1",
        extra_hosts="100.100.10.5, , localhost",
        include_tailscale=True,
    )
    assert hosts == ["127.0.0.1", "100.100.10.5", "localhost"]
    assert resolve_gateway_bind_hosts("100.100.10.5", include_tailscale=True) == ["100.100.10.5"]

    monkeypatch.setattr(gw_srv_mod, "probe_tailscale", lambda: (False, False, None, None))
    assert resolve_gateway_bind_hosts("localhost", include_tailscale=True) == ["localhost"]
    assert resolve_gateway_bind_hosts("127.0.0.1", include_tailscale=False) == ["127.0.0.1"]

    for bad_port in (0, 70000, True):
        with pytest.raises(MT5GatewayConfigError):
            build_gateway_bind_sockets(["127.0.0.1"], bad_port)

    probe_sock = socket.socket(socket.AF_INET, socket.SOCK_STREAM)
    probe_sock.bind(("127.0.0.1", 0))
    free_port = probe_sock.getsockname()[1]
    probe_sock.close()

    with pytest.raises(OSError):
        build_gateway_bind_sockets(["localhost", "127.0.0.1"], free_port)

    bound = build_gateway_bind_sockets(["localhost"], free_port)
    assert len(bound) == 1
    try:
        with pytest.raises(OSError):
            build_gateway_bind_sockets(["127.0.0.1"], free_port)
    finally:
        for s in bound:
            s.close()


def test_gateway_idempotency_cache_helpers() -> None:
    """GatewayIdempotencyCache TTL/capacity eviction works deterministically."""

    async def _exercise_cache() -> None:
        cache = GatewayIdempotencyCache(inflight_ttl_seconds=0.01, completed_ttl_seconds=0.01, max_entries=16)
        assert await cache.begin("k1") == ("ACQUIRED", None)
        assert await cache.begin("k1") == ("IN_FLIGHT", None)
        await cache.complete("k1", {"success": True, "ticket": 1})
        assert await cache.begin("k1") == ("COMPLETED", {"success": True, "ticket": 1})
        await cache.release("k1")
        assert await cache.begin("k1") == ("COMPLETED", {"success": True, "ticket": 1})
        await cache.release("k1", force=True)
        assert await cache.begin("k1") == ("ACQUIRED", None)

        # Fill capacity >= max_entries=16 and force expiry pruning
        for idx in range(20):
            await cache.begin(f"cap_{idx}")
        await asyncio.sleep(0.02)
        assert await cache.begin("fresh") == ("ACQUIRED", None)

    asyncio.run(_exercise_cache())


@pytest.mark.asyncio
async def test_gateway_end_to_end_19_methods_and_ea_relay(
    monkeypatch: pytest.MonkeyPatch,
    tmp_path: Path,
) -> None:
    """Full 19-method SimulatedBrokerAdapter + EA relay integration over ASGI transport."""
    broker = SimulatedBrokerAdapter(initial_balance=10000.0)
    broker.set_tick("EURUSD", 1.1000, 1.1002)
    hb_mgr = HeartbeatManager(mt5_common_path=str(tmp_path), expected_magic=20250101)
    app = create_gateway_app(broker, auth_token=VALID_TOKEN, heartbeat_manager=hb_mgr)
    session = _install_asgi_session(monkeypatch, app)

    adapter = MT5RemoteGatewayAdapter(gateway_url="http://127.0.0.1:8080", api_token=VALID_TOKEN, timeout=5.0)
    try:
        assert await adapter.is_connected() is False
        assert await adapter.ensure_connected() is True
        assert await adapter.is_connected() is True

        tick = await adapter.get_tick("EURUSD")
        assert tick["bid"] == pytest.approx(1.1000)
        cur = await adapter.get_current_price("EURUSD")
        assert cur["ask"] == pytest.approx(1.1002)
        spread = await adapter.get_spread("EURUSD")
        assert spread["spread_points"] > 0.0
        quote = await adapter.get_quote("EURUSD")
        assert quote is not None and quote["bid"] == pytest.approx(1.1000)

        # Market order + idempotent duplicate replay
        mkt = OrderRequest(
            symbol="EURUSD",
            direction="buy",
            volume=0.10,
            order_type="MARKET",
            price=1.1002,
            sl=1.0950,
            tp=1.1100,
            client_order_id="cid_mkt_1",
            comment="N:a1b2|test",
        )
        res1 = await adapter.submit_order(
            mkt, expiration_utc=datetime(2026, 12, 10, tzinfo=timezone.utc), max_spread_multiplier=5.0
        )
        res2 = await adapter.submit_order(mkt)
        assert res1["success"] is True
        assert res2["ticket"] == res1["ticket"]

        positions = await adapter.get_positions()
        assert len(positions) == 1
        assert len(await adapter.get_open_positions()) == 1
        assert len(await adapter.get_open_positions("EURUSD")) == 1
        assert len(await adapter.get_open_positions("GBPUSD")) == 0

        acc = await adapter.get_account_info()
        assert acc["balance"] == pytest.approx(10000.0)

        # Pending order lifecycle: submit -> get_orders -> modify_pending_order -> cancel_order
        pend = OrderRequest(
            symbol="EURUSD",
            direction="buy",
            volume=0.05,
            order_type="BUY_LIMIT",
            price=1.0900,
            sl=1.0850,
            tp=1.1000,
            client_order_id="cid_pend_1",
        )
        p_res = await adapter.submit_order(pend)
        assert p_res["success"] is True
        assert len(await adapter.get_orders("EURUSD")) == 1

        mod_res = await adapter.modify_pending_order(
            "cid_pend_1",
            price=1.0910,
            sl=1.0860,
            tp=1.1020,
            expiration_utc=datetime(2026, 12, 11, tzinfo=timezone.utc),
        )
        assert mod_res["success"] is True
        assert mod_res["price"] == pytest.approx(1.0910)

        assert await adapter.cancel_order("cid_pend_1") is True
        assert await adapter.cancel_order("cid_pend_missing") is False

        # Close single & close all + history
        close_res = await adapter.close_position(int(res1["ticket"]), lots=0.05)
        assert close_res["success"] is True
        all_closed = await adapter.close_all_positions(comment="GateKill")
        assert all_closed["closed"] == 1 and all_closed["failed"] == 0

        deals = await adapter.get_deal_history(
            symbol="EURUSD",
            date_from=datetime(2026, 12, 1, tzinfo=timezone.utc),
            date_to=datetime(2026, 12, 31, tzinfo=timezone.utc),
        )
        assert len(deals) >= 1
        order_hist = await adapter.get_order_history(ticket=int(res1["ticket"]))
        assert isinstance(order_hist, list)

        # EA Heartbeat + Status + Command Relay
        hb_res = await adapter.send_ea_heartbeat()
        assert hb_res["success"] is True
        assert int(hb_mgr.heartbeat_file.read_text(encoding="utf-8")) > 0

        hb_mgr.ea_heartbeat_file.write_text(f"{int(time.time())}|magic=20250101", encoding="utf-8")
        ea_stat = await adapter.get_ea_status(stale_threshold_seconds=240.0, expected_magic=20250101)
        assert ea_stat["alive"] is True and ea_stat["magic_match"] is True

        shot_res = await adapter.send_ea_command("CAPTURE_SCREENSHOT", {"symbol": "EURUSD", "filepath": "chart_1.png"})
        assert shot_res["success"] is True
        cmd_json = json.loads((tmp_path / "monika_ea_cmd.json").read_text(encoding="utf-8"))
        assert cmd_json["command"] == "CAPTURE_SCREENSHOT" and cmd_json["filepath"] == "chart_1.png"

        assert (await adapter.send_ea_command("READ_ACK"))["success"] is False
        (tmp_path / "monika_ea_cmd_ack.json").write_text("{corrupt", encoding="utf-8")
        assert (await adapter.send_ea_command("READ_ACK"))["error"] == "Corrupt EA ack JSON"
        (tmp_path / "monika_ea_cmd_ack.json").write_text(
            json.dumps({"command": "CAPTURE_SCREENSHOT", "success": True}), encoding="utf-8"
        )
        ack_ok = await adapter.send_ea_command("READ_ACK")
        assert ack_ok["success"] is True and ack_ok["ack"]["success"] is True

        em_res = await adapter.send_ea_command("EMERGENCY_CLOSE_ALL", {"comment": "RemotePanic"})
        assert em_res["success"] is True
        stale_written = int(hb_mgr.heartbeat_file.read_text(encoding="utf-8"))
        assert int(time.time()) - stale_written >= 290
    finally:
        await session.aclose()


@pytest.mark.asyncio
async def test_gateway_auth_errors_edge_branches_and_fail_closed_paths(
    monkeypatch: pytest.MonkeyPatch,
    tmp_path: Path,
) -> None:
    """Exercise all server/adapter error paths, timeouts, bad inputs, and auth rejection."""
    with pytest.raises(MT5GatewayConfigError):
        create_gateway_app(_RichStubBroker(), auth_token=VALID_TOKEN, request_timeout_seconds=0.0)
    with pytest.raises(MT5GatewayConfigError):
        create_gateway_app(_RichStubBroker(), auth_token=VALID_TOKEN, close_all_timeout_seconds=True)

    broker = _RichStubBroker()
    hb_mgr = HeartbeatManager(mt5_common_path=str(tmp_path))
    app = create_gateway_app(
        broker,
        auth_token=VALID_TOKEN,
        heartbeat_manager=hb_mgr,
        request_timeout_seconds=0.05,
        close_all_timeout_seconds=0.2,
    )
    session = _install_asgi_session(monkeypatch, app)

    try:
        # Unauthorized adapter fails closed across every method
        unauth = MT5RemoteGatewayAdapter(gateway_url="http://127.0.0.1:8080", api_token="wrong_token_000000")
        assert await unauth.ensure_connected() is False
        assert "error" in await unauth.get_tick("EURUSD")
        assert "error" in await unauth.get_spread("EURUSD")
        assert await unauth.get_quote("EURUSD") is None
        assert await unauth.get_bars("EURUSD") == []
        assert await unauth.get_order_book("EURUSD") == {}
        assert (await unauth.submit_order({"symbol": "EURUSD", "volume": 0.1}))["success"] is False
        assert await unauth.cancel_order("x") is False
        assert (await unauth.modify_pending_order("1", price=1.1))["success"] is False
        assert (await unauth.close_position(1))["success"] is False
        assert (await unauth.close_all_positions())["failed"] == 1
        assert await unauth.get_orders() == []
        assert await unauth.get_positions() == []
        assert "error" in await unauth.get_account_info()
        assert await unauth.get_deal_history() == []
        assert await unauth.get_order_history() == []
        assert (await unauth.send_ea_heartbeat())["success"] is False
        assert (await unauth.get_ea_status())["alive"] is False
        assert (await unauth.send_ea_command("CAPTURE_SCREENSHOT"))["success"] is False

        # Client-side validation branches
        adapter = MT5RemoteGatewayAdapter(gateway_url="http://127.0.0.1:8080", api_token=VALID_TOKEN)
        assert "error" in await adapter.get_tick("")
        assert (await adapter.get_spread(""))["error"] == "Symbol is required"
        assert await adapter.get_quote("") is None
        assert await adapter.get_bars("", "H1", 10) == []
        assert await adapter.get_bars("EURUSD", "H1", 0) == []
        assert await adapter.get_order_book("") == {}
        assert (await adapter.submit_order({"symbol": "", "volume": 0.1}))["success"] is False
        assert (await adapter.submit_order({"symbol": "EURUSD", "volume": 0.0}))["success"] is False
        assert (await adapter.submit_order({"symbol": "EURUSD", "volume": float("nan")}))["success"] is False
        assert (await adapter.submit_order({"symbol": "EURUSD", "volume": "bad"}))["success"] is False
        assert (await adapter.submit_order({"symbol": "EURUSD", "volume": 0.1, "sl": "bad"}))["success"] is False
        assert (await adapter.submit_order({"symbol": "EURUSD", "volume": 0.1, "sl": True}))["success"] is False
        assert (await adapter.submit_order({"symbol": "EURUSD", "volume": 0.1, "price": -1.0}))["success"] is False
        assert (await adapter.submit_order({"symbol": "EURUSD", "volume": 0.1, "sl": -1.0}))["success"] is False
        assert (await adapter.submit_order({"symbol": "EURUSD", "volume": 0.1, "tp": float("inf")}))["success"] is False
        assert await adapter.cancel_order("") is False
        assert (await adapter.modify_pending_order(None, price=1.1))["success"] is False
        assert (await adapter.modify_pending_order("1", price=0.0))["success"] is False
        assert (await adapter.modify_pending_order("1", sl=-0.5))["success"] is False
        assert (await adapter.modify_pending_order("1", tp=-0.5))["success"] is False
        assert (await adapter.modify_pending_order("1"))["success"] is False
        assert (await adapter.close_position(0))["success"] is False
        assert (await adapter.close_position(1, lots=0.0))["success"] is False
        assert (await adapter.send_ea_heartbeat(0))["success"] is False
        assert (await adapter.send_ea_command(""))["success"] is False

        # Happy stubs including DataFrame bars, order_book, order_history, disconnected health
        bars = await adapter.get_bars("EURUSD", "M15", 50)
        assert len(bars) == 1 and bars[0]["timeframe"] == "M15"
        assert "bids" in await adapter.get_order_book("EURUSD")
        safe_types = await adapter.get_order_book("JSON_TYPES")
        assert safe_types["nan"] is None
        assert safe_types["dec"] == pytest.approx(12.34)
        assert safe_types["dec_nan"] is None
        assert safe_types["naive_dt"].endswith("+00:00")
        assert safe_types["date"] == "2026-12-09"
        assert safe_types["tuple"] == [1, 3.14, "custom_repr"]
        assert (
            len(
                await adapter.get_order_history(
                    symbol="EURUSD", date_from="2026-12-01T00:00:00Z", date_to="2026-12-10T00:00:00"
                )
            )
            == 1
        )

        broker.connected = False
        assert await adapter.ensure_connected() is False
        assert await adapter.is_connected() is False
        broker.connected = True

        # Broker error / bad_type / reject / timeout / exception modes
        broker.mode = "error"
        assert "error" in await adapter.get_tick("EURUSD")
        assert "error" in await adapter.get_spread("EURUSD")
        assert await adapter.get_quote("EURUSD") is None

        broker.mode = "bad_type"
        assert "error" in await adapter.get_tick("EURUSD")
        assert "error" in await adapter.get_spread("EURUSD")
        assert await adapter.get_quote("EURUSD") is None
        assert await adapter.get_bars("EURUSD") == []
        assert await adapter.get_order_book("EURUSD") == {}
        assert (await adapter.submit_order({"symbol": "EURUSD", "volume": 0.1, "client_order_id": "bad_res"}))[
            "success"
        ] is False
        assert (await adapter.modify_pending_order("1", price=1.2))["success"] is False
        assert await adapter.get_orders() == []
        assert await adapter.get_positions() == []
        assert "error" in await adapter.get_account_info()
        assert (await adapter.close_position(5))["success"] is False
        assert (await adapter.close_all_positions())["total"] == 0
        assert await adapter.get_deal_history() == []
        assert await adapter.get_order_history() == []

        broker.mode = "reject"
        rej = await adapter.submit_order({"symbol": "EURUSD", "volume": 0.1, "client_order_id": "rej_1"})
        assert rej["success"] is False
        broker.mode = "normal"

        # Unexpected exception & non-504 HTTPException on submit release idempotency lock
        broker.raise_on_submit = RuntimeError("Temporary MT5 COM glitch")
        err_no_idem = await adapter.submit_order({"symbol": "EURUSD", "volume": 0.1})
        assert err_no_idem["success"] is False
        err_sub = await adapter.submit_order({"symbol": "EURUSD", "volume": 0.1, "client_order_id": "exc_1"})
        assert err_sub["success"] is False
        assert err_sub.get("ambiguous") is True
        err_ambig_retry = await adapter.submit_order({"symbol": "EURUSD", "volume": 0.1, "client_order_id": "exc_1"})
        assert "409" in err_ambig_retry["error"]
        broker.raise_on_submit = HTTPException(status_code=400, detail="Bad broker params")
        err_http = await adapter.submit_order({"symbol": "EURUSD", "volume": 0.1, "client_order_id": "exc_http_400"})
        assert "400" in err_http["error"]
        broker.raise_on_submit = None
        ok_after_exc = await adapter.submit_order(
            {"symbol": "EURUSD", "volume": 0.1, "client_order_id": "exc_http_400"}
        )
        assert ok_after_exc["success"] is True

        # Timeout (504) keeps ambiguity lock -> concurrent/second retry gets 409 conflict
        broker.delay_seconds = 0.15
        timeout_sub = await adapter.submit_order({"symbol": "EURUSD", "volume": 0.1, "client_order_id": "tmo_1"})
        assert "504" in timeout_sub["error"]
        broker.delay_seconds = 0.0
        conflict_sub = await adapter.submit_order({"symbol": "EURUSD", "volume": 0.1, "client_order_id": "tmo_1"})
        assert "409" in conflict_sub["error"]

        # Direct HTTP validation on server routes (symbol, datetime, screenshot traversal, EA skew, unknown command)
        async with httpx.AsyncClient(transport=httpx.ASGITransport(app=app), base_url="http://127.0.0.1:8080") as raw:
            hdr = {"Authorization": f"Bearer {VALID_TOKEN}"}
            assert (await raw.get("/tick/EUR..USD", headers=hdr)).status_code == 400
            assert (await raw.get("/deals?date_from=%20", headers=hdr)).status_code == 200
            assert (await raw.get("/deals?date_from=not-iso", headers=hdr)).status_code == 400
            assert (
                await raw.post(
                    "/orders",
                    json={"symbol": "EURUSD", "direction": "buy", "volume": 0.1, "entry_price": 0.0},
                    headers=hdr,
                )
            ).status_code == 200
            assert (await raw.patch("/orders/%20", json={"price": 1.1}, headers=hdr)).status_code == 400
            assert (await raw.patch("/orders/10", json={}, headers=hdr)).status_code == 400
            assert (await raw.delete("/orders/%20", headers=hdr)).status_code == 400
            assert (await raw.post("/positions/0/close", json={}, headers=hdr)).status_code == 400
            assert (await raw.post("/ea/heartbeat", json={"timestamp": 0}, headers=hdr)).status_code == 400
            assert (
                await raw.post("/ea/heartbeat", json={"timestamp": int(time.time()) + 500}, headers=hdr)
            ).status_code == 400
            assert (
                await raw.post(
                    "/ea/command", json={"command": "CAPTURE_SCREENSHOT", "filepath": "../secret.png"}, headers=hdr
                )
            ).status_code == 400
            assert (
                await raw.post("/ea/command", json={"command": "CAPTURE_SCREENSHOT"}, headers=hdr)
            ).status_code == 200
            assert (await raw.post("/ea/command", json={"command": "DROP_ALL_TABLES"}, headers=hdr)).status_code == 400
            assert (
                await raw.post(
                    "/orders",
                    json={"symbol": "EURUSD", "direction": "buy", "volume": -1.0, "entry_price": 0.0},
                    headers=hdr,
                )
            ).status_code == 422
    finally:
        await session.aclose()


@pytest.mark.asyncio
async def test_gateway_adapter_transport_and_malformed_json_branches(monkeypatch: pytest.MonkeyPatch) -> None:
    """Cover malformed JSON 200 responses, non-dict 200 responses, and aiohttp transport errors."""
    adapter = MT5RemoteGatewayAdapter(gateway_url="http://127.0.0.1:8080", api_token=VALID_TOKEN)

    # 1. Valid 200 but status="degraded" and connected=False
    _install_static_session(
        monkeypatch, _StaticSession(lambda *a, **kw: _StaticResponse(200, json_val={"connected": False}))
    )
    assert await adapter.ensure_connected() is False
    _install_static_session(
        monkeypatch, _StaticSession(lambda *a, **kw: _StaticResponse(200, json_val={"status": "degraded"}))
    )
    assert await adapter.ensure_connected() is False

    # 2. Valid 200 with non-dict / non-list payload and malformed JSON
    _install_static_session(monkeypatch, _StaticSession(lambda *a, **kw: _StaticResponse(200, json_val=["bad-type"])))
    assert await adapter.ensure_connected() is False
    assert "error" in await adapter.get_tick("EURUSD")
    assert "error" in await adapter.get_spread("EURUSD")
    assert await adapter.get_quote("EURUSD") is None
    assert await adapter.get_order_book("EURUSD") == {}
    assert (await adapter.submit_order({"symbol": "EURUSD", "volume": 0.1}))["success"] is False
    assert (await adapter.modify_pending_order("1", price=1.1))["success"] is False
    assert (await adapter.close_position(1))["success"] is False
    assert (await adapter.close_all_positions())["failed"] == 1
    assert "error" in await adapter.get_account_info()
    assert (await adapter.send_ea_heartbeat(int(time.time())))["success"] is False
    assert (await adapter.get_ea_status())["alive"] is False
    assert (await adapter.send_ea_command("READ_ACK"))["success"] is False

    _install_static_session(monkeypatch, _StaticSession(lambda *a, **kw: _StaticResponse(200, json_val={"bad": True})))
    assert await adapter.get_bars("EURUSD") == []
    assert await adapter.get_orders() == []
    assert await adapter.get_positions() == []
    assert await adapter.get_deal_history() == []
    assert await adapter.get_order_history() == []

    _install_static_session(
        monkeypatch, _StaticSession(lambda *a, **kw: _StaticResponse(200, json_val={"success": False}))
    )
    assert await adapter.cancel_order("cid_false") is False

    _install_static_session(
        monkeypatch, _StaticSession(lambda *a, **kw: _StaticResponse(200, json_exc=ValueError("bad json")))
    )
    assert await adapter.ensure_connected() is False
    assert await adapter.cancel_order("cid_empty_200") is True

    # 3. Transport ClientError flips _connected=False and generic RuntimeError is caught fail-closed
    _install_static_session(
        monkeypatch, _StaticSession(lambda *a, **kw: _StaticResponse(200, json_val={"status": "ok"}))
    )
    assert await adapter.ensure_connected() is True
    assert await adapter.is_connected() is True

    def _raise_client_err(*args: Any, **kwargs: Any) -> Any:
        raise aiohttp.ClientConnectionError("WireGuard dropped")

    _install_static_session(monkeypatch, _StaticSession(_raise_client_err))
    assert "error" in await adapter.get_tick("EURUSD")
    assert await adapter.is_connected() is False

    def _raise_unexpected(*args: Any, **kwargs: Any) -> Any:
        raise RuntimeError("Unexpected client error")

    _install_static_session(monkeypatch, _StaticSession(_raise_unexpected))
    assert (await adapter.submit_order({"symbol": "EURUSD", "volume": 0.1}))["success"] is False


@pytest.mark.asyncio
async def test_gateway_real_tcp_serve_and_cli_entrypoint(
    monkeypatch: pytest.MonkeyPatch,
    tmp_path: Path,
) -> None:
    """Verify real TCP Uvicorn loop serve(), socket cleanup, env config validation, and CLI main."""
    monkeypatch.setenv("MT5_GATEWAY_TOKEN", VALID_TOKEN)
    monkeypatch.setenv("MT5_GATEWAY_HOST", "127.0.0.1")
    monkeypatch.setenv("MT5_GATEWAY_PORT", "0")
    with pytest.raises(MT5GatewayConfigError):
        MT5ExecutionGatewayServer(_RichStubBroker())

    probe = socket.socket(socket.AF_INET, socket.SOCK_STREAM)
    probe.bind(("127.0.0.1", 0))
    free_port = probe.getsockname()[1]
    probe.close()

    monkeypatch.setenv("MT5_GATEWAY_PORT", str(free_port))
    monkeypatch.setattr(gw_srv_mod, "probe_tailscale", lambda: (False, False, None, None))
    hb_mgr = HeartbeatManager(mt5_common_path=str(tmp_path))
    server = MT5ExecutionGatewayServer(_RichStubBroker(), heartbeat_manager=hb_mgr, include_tailscale=True)
    shutdown_event = asyncio.Event()

    async def _shutdown_soon() -> None:
        for _ in range(40):
            try:
                async with aiohttp.ClientSession() as client:
                    async with client.get(
                        f"http://127.0.0.1:{free_port}/health",
                        headers={"Authorization": f"Bearer {VALID_TOKEN}"},
                    ) as resp:
                        if resp.status == 200:
                            break
            except OSError:
                await asyncio.sleep(0.05)
        shutdown_event.set()

    shut_task = asyncio.create_task(_shutdown_soon())
    await server.serve(shutdown_event=shutdown_event)
    await shut_task

    # Also test exit without shutdown_event + socket close OSError path
    class _BrokenSock:
        def close(self) -> None:
            raise OSError("already closed")

    monkeypatch.setattr(gw_srv_mod, "build_gateway_bind_sockets", lambda _h, _p: [_BrokenSock()])
    srv2 = MT5ExecutionGatewayServer(
        _RichStubBroker(), auth_token=VALID_TOKEN, host="127.0.0.1", port=free_port, include_tailscale=False
    )

    async def _fast_serve(self: Any, sockets: Any = None) -> None:
        return None

    monkeypatch.setattr(gw_srv_mod.uvicorn.Server, "serve", _fast_serve)
    await srv2.serve(shutdown_event=asyncio.Event())
    await srv2.serve(sockets=[], shutdown_event=None)

    # CLI main() + __main__ guard via run_path (zero sys.modules RuntimeWarning)
    monkeypatch.setattr(gw_srv_mod, "load_settings", lambda: {"execution": {"adapter_type": "live"}})

    def _fake_asyncio_run(coro: Any) -> None:
        coro.close()

    monkeypatch.setattr(asyncio, "run", _fake_asyncio_run)
    assert gateway_main(["--host", "127.0.0.1", "--port", str(free_port), "--dry-run", "--no-tailscale"]) == 0

    monkeypatch.setattr(
        sys,
        "argv",
        ["mt5_gateway_server", "--host", "127.0.0.1", "--port", str(free_port), "--dry-run", "--no-tailscale"],
    )
    script_path = Path(str(gw_srv_mod.__file__))
    with pytest.raises(SystemExit) as exit_info:
        runpy.run_path(str(script_path), run_name="__main__")
    assert exit_info.value.code == 0
