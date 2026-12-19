"""Concurrency tests for MT5 RPC thread-safety, TCP framing reset, and Gateway idempotency (RC-36)."""

from __future__ import annotations

import threading
from typing import Any

import pytest

from monika.infrastructure.brokers.mt5_gateway_server import GatewayIdempotencyCache
from monika.infrastructure.brokers.mt5_remote_gateway_adapter import MT5RemoteGatewayAdapter
from monika.infrastructure.brokers.mt5_rpc_bridge import (
    MT5AuthenticatedRpcClient,
    MT5AuthenticatedRpcServer,
)


class _ProbeMT5Module:
    def __init__(self) -> None:
        self._active = 0
        self._guard = threading.Lock()
        self.overlap_detected = False
        self.calls: list[str] = []

    def symbol_info_tick(self, symbol: str) -> dict[str, Any]:
        with self._guard:
            self._active += 1
            if self._active > 1:
                self.overlap_detected = True
            self.calls.append(f"tick:{symbol}")
        try:
            threading.Event().wait(0.08 if symbol == "SLOW" else 0.01)
            return {"symbol": symbol, "bid": 1.1, "ask": 1.1002}
        finally:
            with self._guard:
                self._active -= 1

    def order_send(self, req: dict[str, Any]) -> dict[str, Any]:
        with self._guard:
            self._active += 1
            if self._active > 1:
                self.overlap_detected = True
            self.calls.append("order_send")
        try:
            threading.Event().wait(0.01)
            return {"retcode": 10009, "order": 4242, "marker": req.get("marker")}
        finally:
            with self._guard:
                self._active -= 1


def test_mt5_rpc_server_serializes_concurrent_calls_and_client_resets_socket_on_timeout() -> None:
    secret = "s" * 24
    mt5_probe = _ProbeMT5Module()
    server = MT5AuthenticatedRpcServer(("127.0.0.1", 0), mt5_probe, secret=secret, timeout=2.0)
    host, port = server.server_address
    srv_thread = threading.Thread(target=server.serve_forever, daemon=True)
    srv_thread.start()

    try:
        # 1. Server serializes 6 concurrent client threads (0 overlapping calls into MT5 C-extension)
        errors: list[Exception] = []

        def _worker(idx: int) -> None:
            try:
                client = MT5AuthenticatedRpcClient(host, port, secret=secret, timeout=2.0)
                try:
                    res = client.call("symbol_info_tick", f"PAIR{idx}")
                    assert res["symbol"] == f"PAIR{idx}"
                finally:
                    client.close()
            except Exception as exc:
                errors.append(exc)

        threads = [threading.Thread(target=_worker, args=(i,)) for i in range(6)]
        for th in threads:
            th.start()
        for th in threads:
            th.join(timeout=5.0)
        assert not errors, f"Concurrent RPC errors: {errors}"
        assert mt5_probe.overlap_detected is False

        # 2. Client resets socket on timeout so the next order_send never receives stale SLOW reply
        client = MT5AuthenticatedRpcClient(host, port, secret=secret, timeout=2.0)
        try:
            assert client._sock is not None
            client._sock.settimeout(0.02)
            with pytest.raises(TimeoutError):
                client.call("symbol_info_tick", "SLOW")
            assert client._sock is None
            res = client.call("order_send", {"marker": "fresh_reply"})
            assert res.get("marker") == "fresh_reply"
        finally:
            client.close()
    finally:
        server.shutdown()
        server.server_close()
        srv_thread.join(timeout=2.0)


@pytest.mark.asyncio
async def test_gateway_idempotency_cache_and_remote_adapter_ambiguity(monkeypatch: pytest.MonkeyPatch) -> None:
    cache = GatewayIdempotencyCache(inflight_ttl_seconds=0.05, completed_ttl_seconds=300.0)
    st1, _ = await cache.begin("k_ambig")
    assert st1 == "ACQUIRED"
    await cache.mark_ambiguous("k_ambig", "504 Gateway Timeout")

    # Even past inflight TTL, AMBIGUOUS_RECONCILE must stay locked fail-closed
    import asyncio

    await asyncio.sleep(0.08)
    st2, cached = await cache.begin("k_ambig")
    assert st2 == "AMBIGUOUS_RECONCILE"
    assert cached is not None and cached.get("ambiguous") is True

    # Non-forced release must not remove AMBIGUOUS_RECONCILE
    await cache.release("k_ambig")
    st3, _ = await cache.begin("k_ambig")
    assert st3 == "AMBIGUOUS_RECONCILE"

    # Remote adapter flags 504/409/502/503/0 as ambiguous fail-closed
    adapter = MT5RemoteGatewayAdapter(gateway_url="http://127.0.0.1:9", api_token="tok")

    async def _fake_request(*_args: Any, **_kwargs: Any) -> tuple[bool, int, Any, str]:
        return False, 504, None, "Gateway error 504: timeout"

    monkeypatch.setattr(adapter, "_request_json", _fake_request)
    from types import SimpleNamespace

    order_req = SimpleNamespace(
        symbol="EURUSD",
        direction="buy",
        volume=0.1,
        order_type="MARKET",
        price=1.1,
        sl=1.09,
        tp=1.12,
        comment="test",
        client_order_id="cid_504",
    )
    out = await adapter.submit_order(order_req)
    assert out["success"] is False
    assert out["ambiguous"] is True
    assert out["reconciliation_required"] is True
