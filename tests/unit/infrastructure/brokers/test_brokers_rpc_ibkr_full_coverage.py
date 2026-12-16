"""Comprehensive 100% statement & branch coverage tests for MT5 compat, RPC bridge, and IBKR adapter."""

from __future__ import annotations

import asyncio
import datetime as dt_mod
from datetime import datetime, timezone
from pathlib import Path
import hashlib
import hmac as hmac_mod
import runpy
import socket
import socketserver
import ssl
import struct
import sys
import threading
import types
from types import SimpleNamespace
from typing import Any
from unittest.mock import AsyncMock, MagicMock

from cryptography import x509
from cryptography.hazmat.primitives import hashes, serialization
from cryptography.hazmat.primitives.asymmetric import rsa
from cryptography.x509.oid import NameOID
import numpy as np
import pytest

from monika.core.exceptions import BrokerQueryError

import monika.infrastructure.brokers._ibkr_execution_helpers as ibkr_helpers
import monika.infrastructure.brokers.ibkr_adapter as ibkr_mod
from monika.infrastructure.brokers.ibkr_adapter import IBKRBrokerAdapter
import monika.infrastructure.brokers.mt5_compat as compat_mod
from monika.infrastructure.brokers.mt5_compat import (
    MT5BridgeProxy,
    MT5FallbackModule,
    MT5ModuleRegistry,
    get_mt5_module,
    is_mt5linux_available,
    is_native_mt5_available,
)
import monika.infrastructure.brokers.mt5_rpc_bridge as rpc_mod
from monika.infrastructure.brokers.mt5_rpc_bridge import (
    MT5AuthenticatedRpcClient,
    MT5AuthenticatedRpcServer,
    MT5RpcAuthError,
    _MT5RpcHandler,
    _deserialize_value,
    _recv_frame,
    _resolve_auth_config,
    _send_frame,
    _serialize_value,
)


def _generate_mtls_certs(tmp_path: Path) -> tuple[str, str, str, str, str]:
    """Generate ephemeral CA, server cert (SAN localhost/127.0.0.1), and client cert in tmp_path."""
    import ipaddress

    now = datetime.now(timezone.utc)

    def _new_key() -> rsa.RSAPrivateKey:
        return rsa.generate_private_key(public_exponent=65537, key_size=2048)

    ca_key = _new_key()
    ca_name = x509.Name([x509.NameAttribute(NameOID.COMMON_NAME, "MonikaTestCA")])
    ca_ski = x509.SubjectKeyIdentifier.from_public_key(ca_key.public_key())
    ca_aki = x509.AuthorityKeyIdentifier.from_issuer_subject_key_identifier(ca_ski)
    ca_cert = (
        x509.CertificateBuilder()
        .subject_name(ca_name)
        .issuer_name(ca_name)
        .public_key(ca_key.public_key())
        .serial_number(x509.random_serial_number())
        .not_valid_before(now - dt_mod.timedelta(minutes=5))
        .not_valid_after(now + dt_mod.timedelta(days=1))
        .add_extension(x509.BasicConstraints(ca=True, path_length=None), critical=True)
        .add_extension(
            x509.KeyUsage(
                digital_signature=False,
                content_commitment=False,
                key_encipherment=False,
                data_encipherment=False,
                key_agreement=False,
                key_cert_sign=True,
                crl_sign=True,
                encipher_only=False,
                decipher_only=False,
            ),
            critical=True,
        )
        .add_extension(ca_ski, critical=False)
        .add_extension(ca_aki, critical=False)
        .sign(ca_key, hashes.SHA256())
    )

    srv_key = _new_key()
    srv_name = x509.Name([x509.NameAttribute(NameOID.COMMON_NAME, "127.0.0.1")])
    srv_cert = (
        x509.CertificateBuilder()
        .subject_name(srv_name)
        .issuer_name(ca_name)
        .public_key(srv_key.public_key())
        .serial_number(x509.random_serial_number())
        .not_valid_before(now - dt_mod.timedelta(minutes=5))
        .not_valid_after(now + dt_mod.timedelta(days=1))
        .add_extension(
            x509.SubjectAlternativeName(
                [x509.DNSName("localhost"), x509.IPAddress(ipaddress.IPv4Address("127.0.0.1"))]
            ),
            critical=False,
        )
        .add_extension(x509.SubjectKeyIdentifier.from_public_key(srv_key.public_key()), critical=False)
        .add_extension(ca_aki, critical=False)
        .sign(ca_key, hashes.SHA256())
    )

    cli_key = _new_key()
    cli_name = x509.Name([x509.NameAttribute(NameOID.COMMON_NAME, "MonikaTestClient")])
    cli_cert = (
        x509.CertificateBuilder()
        .subject_name(cli_name)
        .issuer_name(ca_name)
        .public_key(cli_key.public_key())
        .serial_number(x509.random_serial_number())
        .not_valid_before(now - dt_mod.timedelta(minutes=5))
        .not_valid_after(now + dt_mod.timedelta(days=1))
        .add_extension(x509.SubjectKeyIdentifier.from_public_key(cli_key.public_key()), critical=False)
        .add_extension(ca_aki, critical=False)
        .sign(ca_key, hashes.SHA256())
    )

    ca_pem = tmp_path / "ca.pem"
    srv_cert_pem = tmp_path / "srv.pem"
    srv_key_pem = tmp_path / "srv.key"
    cli_cert_pem = tmp_path / "cli.pem"
    cli_key_pem = tmp_path / "cli.key"

    ca_pem.write_bytes(ca_cert.public_bytes(serialization.Encoding.PEM))
    srv_cert_pem.write_bytes(srv_cert.public_bytes(serialization.Encoding.PEM))
    srv_key_pem.write_bytes(
        srv_key.private_bytes(
            serialization.Encoding.PEM, serialization.PrivateFormat.PKCS8, serialization.NoEncryption()
        )
    )
    cli_cert_pem.write_bytes(cli_cert.public_bytes(serialization.Encoding.PEM))
    cli_key_pem.write_bytes(
        cli_key.private_bytes(
            serialization.Encoding.PEM, serialization.PrivateFormat.PKCS8, serialization.NoEncryption()
        )
    )
    return str(ca_pem), str(srv_cert_pem), str(srv_key_pem), str(cli_cert_pem), str(cli_key_pem)


# ---------------------------------------------------------------------------
# 1. mt5_compat.py full coverage
# ---------------------------------------------------------------------------


def test_mt5_compat_full_coverage(monkeypatch: pytest.MonkeyPatch) -> None:
    MT5ModuleRegistry.reset()
    try:
        # Platform and import checks
        monkeypatch.setattr(sys, "platform", "linux")
        assert is_native_mt5_available() is False
        monkeypatch.setattr(sys, "platform", "win32")
        monkeypatch.setitem(sys.modules, "MetaTrader5", None)
        assert is_native_mt5_available() is False

        monkeypatch.setenv("MT5_RPC_SECRET", "short")
        monkeypatch.delenv("MT5_RPC_TLS_CA", raising=False)
        assert is_mt5linux_available() is False
        monkeypatch.setenv("MT5_RPC_SECRET", "super-secret-token-123456")
        assert is_mt5linux_available() is True
        with monkeypatch.context() as mp_mod:
            mp_mod.setitem(sys.modules, "monika.infrastructure.brokers.mt5_rpc_bridge", None)
            assert is_mt5linux_available() is False

        # _validate_rpc_host branches
        monkeypatch.setenv("MT5_RPC_ALLOW_REMOTE", "true")
        MT5BridgeProxy._validate_rpc_host("not-an-ip-host")
        monkeypatch.delenv("MT5_RPC_ALLOW_REMOTE", raising=False)
        monkeypatch.setenv("MT5_RPYC_ALLOW_REMOTE", "yes")
        MT5BridgeProxy._validate_rpc_host("not-an-ip-host")

        # get_mt5_module branches: cached, native failing -> mt5linux branch
        MT5ModuleRegistry.set("cached_mod")
        assert get_mt5_module() == "cached_mod"
        MT5ModuleRegistry.reset()

        monkeypatch.setattr(compat_mod, "is_native_mt5_available", lambda: True)
        monkeypatch.setitem(sys.modules, "MetaTrader5", None)
        monkeypatch.setattr(compat_mod, "is_mt5linux_available", lambda: True)
        bridge_inst = get_mt5_module(host="127.0.0.1", port=18812)
        assert isinstance(bridge_inst, MT5BridgeProxy)

        # MT5BridgeProxy uninitialized forwarding & error paths
        proxy = MT5BridgeProxy()
        assert proxy.terminal_info() is None
        assert proxy.symbol_info("EURUSD") is None
        assert proxy.symbol_info_tick("EURUSD") is None
        assert proxy.orders_get() == ()
        assert proxy.history_deals_get() == ()
        assert proxy.history_orders_get() == ()
        assert proxy.copy_rates_from_pos() is None
        assert proxy.copy_rates_range() is None
        assert proxy.order_check() is None
        assert proxy.order_calc_margin() is None
        assert proxy.order_calc_profit() is None
        assert proxy.order_send() is None
        assert proxy.market_book_add("EURUSD") is False
        assert proxy.market_book_get("EURUSD") is None
        assert proxy.market_book_release("EURUSD") is False

        with pytest.raises(AttributeError):
            _ = proxy._private_attr

        # __getattr__ when _ensure_client fails -> AttributeError
        monkeypatch.setattr(proxy, "_ensure_client", MagicMock(side_effect=RuntimeError("no client")))
        with pytest.raises(AttributeError):
            _ = proxy.nonexistent_public_method

        # Proxy with fake _bridge_client hitting initialize False, shutdown exceptions, last_error, __getattr__
        class _BadClose:
            def shutdown(self) -> None:
                raise RuntimeError("shutdown fail")

            def close(self) -> None:
                raise RuntimeError("close fail")

            def initialize(self, **_kw: object) -> bool:
                return False

            def last_error(self) -> object:
                if fail_last["err"]:
                    raise RuntimeError("last_error fail")
                return "not_a_tuple"

            def login(self, **_kw: object) -> bool:
                raise RuntimeError("login fail")

            def custom_rpc_fn(self) -> str:
                return "ok"

        fail_last = {"err": False}
        proxy_err = MT5BridgeProxy()
        proxy_err._bridge_client = _BadClose()
        proxy_err._rpyc_conn = _BadClose()

        assert proxy_err.initialize() is False
        assert proxy_err.login(123) is False
        proxy_err._is_connected = True
        assert proxy_err.last_error() == (-1, "login fail")
        fail_last["err"] = True
        assert proxy_err.last_error() == (-1, "login fail")
        assert proxy_err.custom_rpc_fn() == "ok"
        assert (
            isinstance(proxy_err.TIMEFRAME_H1, int)
            and proxy_err.TIMEFRAME_H1 == compat_mod.MT5_CONSTANTS["TIMEFRAME_H1"]
        )
        with pytest.raises(AttributeError):
            _ = proxy_err.missing_attr_on_client
        proxy_err.shutdown()
        assert proxy_err._bridge_client is None

        # Native check True (line 270) + unconnected proxy shutdown/last_error (386->391, 391->396, 402->409)
        monkeypatch.setattr(sys, "platform", "win32")
        monkeypatch.setitem(sys.modules, "MetaTrader5", SimpleNamespace())
        assert is_native_mt5_available() is True
        unconn_proxy = MT5BridgeProxy()
        unconn_proxy.shutdown()
        assert unconn_proxy.last_error() == (1, "Success")

        # MT5BridgeProxy full _validate_rpc_host, _ensure_client, initialize (win32 vs linux path strip), login OK,
        # last_error OK tuple & exception fallback, account_info, positions_get, ensure_mt5_module wrapping
        monkeypatch.delenv("MT5_RPC_ALLOW_REMOTE", raising=False)
        monkeypatch.delenv("MT5_RPYC_ALLOW_REMOTE", raising=False)
        MT5BridgeProxy._validate_rpc_host("localhost")
        MT5BridgeProxy._validate_rpc_host("127.0.0.1")
        with pytest.raises(ConnectionError, match="Refusing insecure non-loopback"):
            MT5BridgeProxy._validate_rpc_host("8.8.8.8")

        fake_rpc_client = SimpleNamespace(
            initialize=MagicMock(side_effect=[True, False]),
            login=MagicMock(return_value=True),
            last_error=MagicMock(return_value=(-5, "rpc warn")),
            account_info=MagicMock(return_value=SimpleNamespace(login=10)),
            positions_get=MagicMock(return_value=(1,)),
            shutdown=MagicMock(),
            close=MagicMock(),
            __getattr__=lambda _n: None,
        )
        with monkeypatch.context() as mp_br:
            mp_br.setattr(rpc_mod, "MT5AuthenticatedRpcClient", lambda **_kw: fake_rpc_client)
            proxy_ok = MT5BridgeProxy(host="127.0.0.1", port=18812)
            assert proxy_ok.ACCOUNT_TRADE_MODE_DEMO == 0
            mp_br.setattr(sys, "platform", "linux")
            assert proxy_ok.initialize(path="C:/nonexistent/mt5.exe") is True
            assert proxy_ok.last_error() == (-5, "rpc warn")
            assert proxy_ok.login(42, "pw", "srv") is True
            assert proxy_ok.account_info().login == 10
            assert proxy_ok.positions_get() == (1,)
            mp_br.setattr(sys, "platform", "win32")
            assert proxy_ok.initialize(path="C:/MT5/terminal64.exe") is False
            # _ensure_client reuses cached client + initialize exception fallback
            assert proxy_ok._ensure_client() is fake_rpc_client
            proxy_ok._bridge_client = None
            mp_br.setattr(rpc_mod, "MT5AuthenticatedRpcClient", MagicMock(side_effect=RuntimeError("conn down")))
            assert proxy_ok.initialize() is False
            proxy_ok.shutdown()

        # __getattr__ succeeds via _ensure_client() when client wasn't initialized yet
        proxy_lazy = MT5BridgeProxy()
        monkeypatch.setattr(proxy_lazy, "_ensure_client", lambda: SimpleNamespace(lazy_fn=lambda: "lazy_ok"))
        assert proxy_lazy.lazy_fn() == "lazy_ok"

        # get_mt5_module native import success, import warning -> fallback, ensure_mt5_module wrap vs real ModuleType
        MT5ModuleRegistry.reset()
        monkeypatch.setattr(compat_mod, "is_native_mt5_available", lambda: True)
        real_mod = types.ModuleType("MetaTrader5")
        monkeypatch.setitem(sys.modules, "MetaTrader5", real_mod)
        assert get_mt5_module() is real_mod
        MT5ModuleRegistry.reset()

        monkeypatch.setattr(compat_mod, "is_native_mt5_available", lambda: False)
        monkeypatch.setattr(compat_mod, "is_mt5linux_available", lambda: False)
        monkeypatch.delitem(sys.modules, "MetaTrader5", raising=False)
        wrapped = compat_mod.ensure_mt5_module()
        assert isinstance(wrapped, types.ModuleType)
        assert wrapped.ORDER_TYPE_BUY == 0
        assert compat_mod.ensure_mt5_module() is wrapped
        MT5ModuleRegistry.reset()

        monkeypatch.setattr(compat_mod, "is_native_mt5_available", lambda: True)
        monkeypatch.setitem(sys.modules, "MetaTrader5", real_mod)
        monkeypatch.delitem(sys.modules, "MetaTrader5", raising=False)
        import builtins

        orig_import = builtins.__import__

        def _fail_mt5_import(name: str, *a: object, **kw: object) -> object:
            if name == "MetaTrader5":
                raise ImportError("no native dll")
            return orig_import(name, *a, **kw)

        with monkeypatch.context() as mp_imp:
            mp_imp.setattr(builtins, "__import__", _fail_mt5_import)
            assert isinstance(get_mt5_module(), MT5FallbackModule)

        MT5ModuleRegistry.reset()
        monkeypatch.setitem(sys.modules, "MetaTrader5", real_mod)
        monkeypatch.setattr(MT5ModuleRegistry, "get", classmethod(lambda cls: None))
        with monkeypatch.context() as mp_ins:
            mp_ins.setattr(
                sys,
                "modules",
                {k: v for k, v in sys.modules.items() if k != "MetaTrader5"},
            )
        # Direct branch where get_mt5_module returns a real ModuleType inside ensure_mt5_module
        monkeypatch.delitem(sys.modules, "MetaTrader5", raising=False)
        monkeypatch.setattr(compat_mod, "get_mt5_module", lambda host=None, port=None: real_mod)
        assert compat_mod.ensure_mt5_module() is real_mod

        # MT5FallbackModule remaining methods
        fb = MT5FallbackModule()
        assert fb.initialize() is False
        assert fb.login() is False
        assert fb.last_error()[0] == -1
        assert fb.account_info() is None
        assert fb.terminal_info() is None
        assert fb.symbol_info("EURUSD") is None
        assert fb.symbol_info_tick("EURUSD") is None
        assert fb.positions_get() == ()
        assert fb.orders_get() == ()
        fb.shutdown()
        assert fb.history_deals_get() == ()
        assert fb.history_orders_get() == ()
        assert fb.copy_rates_from_pos() is None
        assert fb.copy_rates_range() is None
        assert fb.order_check() is None
        assert fb.order_calc_margin() is None
        assert fb.order_calc_profit() is None
        assert fb.order_send() is None
        assert fb.market_book_add("EURUSD") is False
        assert fb.market_book_get("EURUSD") is None
        assert fb.market_book_release("EURUSD") is False
        assert fb.ORDER_TYPE_BUY == 0
        with pytest.raises(AttributeError):
            _ = fb.NON_EXISTENT_MT5_CONST
    finally:
        MT5ModuleRegistry.reset()


# ---------------------------------------------------------------------------
# 2. mt5_rpc_bridge.py full coverage (incl. mTLS + runpy __main__)
# ---------------------------------------------------------------------------


def test_mt5_rpc_bridge_serialization_and_frames(monkeypatch: pytest.MonkeyPatch) -> None:
    with pytest.raises(MT5RpcAuthError, match="requires MT5_RPC_SECRET"):
        _resolve_auth_config(secret="", tls_ca="", tls_cert="", tls_key="")

    # _send_frame size limit (use small cap via monkeypatch to avoid allocating 16MB)
    monkeypatch.setattr(rpc_mod, "_MAX_FRAME_BYTES", 32)
    dummy_sock: Any = SimpleNamespace(sendall=lambda _b: None)
    with pytest.raises(ValueError, match="exceeds limit"):
        _send_frame(dummy_sock, {"msg": "x" * 100})

    # _recv_frame invalid length & non-dict payload
    bad_len_sock: Any = SimpleNamespace(recv=lambda _n: struct.pack(">I", 0))
    with pytest.raises(ValueError, match="Invalid MT5 RPC frame length"):
        _recv_frame(bad_len_sock)

    arr_bytes = b"[1,2]"
    packets = iter([struct.pack(">I", len(arr_bytes)), arr_bytes])
    non_dict_sock: Any = SimpleNamespace(recv=lambda _n: next(packets))
    monkeypatch.setattr(rpc_mod, "_MAX_FRAME_BYTES", 1024)
    with pytest.raises(ValueError, match="payload type"):
        _recv_frame(non_dict_sock)

    # _serialize_value & _deserialize_value branches
    naive_dt = datetime(2026, 1, 1, 12, 0)
    aware_dt = datetime(2026, 1, 1, 12, 0, tzinfo=timezone.utc)
    assert _deserialize_value(_serialize_value(naive_dt)) == aware_dt
    assert _deserialize_value(_serialize_value(aware_dt)) == aware_dt

    class _NamedLike:
        def _asdict(self) -> dict[str, int]:
            return {"a": 1}

    assert _deserialize_value(_serialize_value(_NamedLike())).a == 1
    assert _deserialize_value(_serialize_value(SimpleNamespace(x=2))).x == 2
    assert _deserialize_value(_serialize_value((1, "two"))) == (1, "two")
    assert _deserialize_value(_serialize_value([1, 2])) == [1, 2]
    assert _deserialize_value(_serialize_value({"k": "v"})) == {"k": "v"}

    rec_dtype = [("time", "i8"), ("close", "f8")]
    non_empty_arr = np.array([(100, 1.25)], dtype=rec_dtype)
    empty_arr = np.empty(0, dtype=rec_dtype)
    plain_arr = np.array([1.0, 2.0])
    assert len(_deserialize_value(_serialize_value(non_empty_arr))) == 1
    assert len(_deserialize_value(_serialize_value(empty_arr))) == 0
    assert _deserialize_value(_serialize_value(plain_arr)) == [1.0, 2.0]

    class _Scalar:
        def item(self) -> int:
            return 42

    assert _serialize_value(_Scalar()) == 42
    assert _serialize_value(object()).startswith("<object")
    assert _deserialize_value((9, 8)) == (9, 8)

    # Fallback when numpy ImportError during __mt5_records__ deserialization
    ser_recs = _serialize_value(non_empty_arr)
    monkeypatch.setitem(sys.modules, "numpy", None)
    ns_recs = _deserialize_value(ser_recs)
    assert ns_recs[0].close == 1.25


def test_mt5_rpc_bridge_mtls_errors_and_main(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    ca_pem, srv_cert_pem, srv_key_pem, cli_cert_pem, cli_key_pem = _generate_mtls_certs(tmp_path)

    class _FakeMT5:
        @staticmethod
        def account_info() -> Any:
            return SimpleNamespace(login=100)

        @staticmethod
        def symbol_info(sym: str) -> Any:
            if sym == "BOOM":
                raise RuntimeError("mt5 boom")
            return SimpleNamespace(name=sym)

    srv = MT5AuthenticatedRpcServer(
        ("127.0.0.1", 0),
        _FakeMT5(),
        secret="",
        tls_ca=ca_pem,
        tls_cert=srv_cert_pem,
        tls_key=srv_key_pem,
        timeout=2.0,
    )
    port = srv.server_address[1]
    t = threading.Thread(target=srv.serve_forever, daemon=True)
    t.start()
    try:
        # mTLS client succeeds without HMAC secret
        client = MT5AuthenticatedRpcClient(
            "127.0.0.1",
            port,
            secret="",
            tls_ca=ca_pem,
            tls_cert=cli_cert_pem,
            tls_key=cli_key_pem,
            timeout=2.0,
        )
        assert client.account_info().login == 100
        with pytest.raises(ConnectionError, match="mt5 boom"):
            client.symbol_info("BOOM")

        # Raw frame tests on mTLS socket: __ping__, unwhitelisted method, invalid args/kwargs types
        raw_ctx = ssl.create_default_context(ssl.Purpose.SERVER_AUTH, cafile=ca_pem)
        raw_ctx.load_cert_chain(certfile=cli_cert_pem, keyfile=cli_key_pem)
        with socket.create_connection(("127.0.0.1", port), timeout=2.0) as s:
            with raw_ctx.wrap_socket(s, server_hostname="127.0.0.1") as ss:
                _recv_frame(ss)  # nonce
                _send_frame(ss, {"mtls": True})
                assert _recv_frame(ss)["ok"] is True
                _send_frame(ss, {"method": "__ping__"})
                assert _recv_frame(ss)["result"] == "pong"
                _send_frame(ss, {"method": "os_system"})
                assert "not whitelisted" in _recv_frame(ss)["error"]
                _send_frame(ss, {"method": "account_info", "args": "bad", "kwargs": []})
                assert _recv_frame(ss)["ok"] is False

        with pytest.raises(AttributeError, match="not whitelisted"):
            client.call("os_system")
        with pytest.raises(AttributeError, match="no whitelisted method"):
            _ = client.os_system

        # Reconnect path on client.call after close(), plus OSError on close()
        client.close()
        client.close()  # idempotent when _sock is None
        assert client.account_info().login == 100  # reconnects when _sock is None
        bad_close_sock: Any = SimpleNamespace(close=MagicMock(side_effect=OSError("close os err")))
        client._sock = bad_close_sock
        client.close()
    finally:
        srv.shutdown()
        srv.server_close()

    # Pure-HMAC server & client (no TLS), plus wrong-secret rejection, stop_requested loop break,
    # non-dict _asdict serialization, empty __mt5_records__ without dtype, short secret, and TLS-without-CA branches
    with pytest.raises(MT5RpcAuthError, match="at least 16"):
        MT5AuthenticatedRpcClient("127.0.0.1", port, secret="short")

    class _NonDictAsDict:
        def _asdict(self) -> str:
            return "not-a-dict"

        def __str__(self) -> str:
            return "fallback-asdict"

    assert _serialize_value(_NonDictAsDict()) == "fallback-asdict"
    assert _deserialize_value({"__mt5_records__": [], "dtype": []}) == []

    hmac_secret = "hmac_secret_token_1234"
    hmac_srv = MT5AuthenticatedRpcServer(("127.0.0.1", 0), _FakeMT5(), secret=hmac_secret, timeout=2.0)
    hmac_port = hmac_srv.server_address[1]
    t_hmac = threading.Thread(target=hmac_srv.serve_forever, daemon=True)
    t_hmac.start()
    try:
        hmac_cli = MT5AuthenticatedRpcClient("127.0.0.1", hmac_port, secret=hmac_secret, timeout=2.0)
        assert hmac_cli.account_info().login == 100
        with pytest.raises(MT5RpcAuthError, match="Unauthorized"):
            MT5AuthenticatedRpcClient("127.0.0.1", hmac_port, secret="wrong_hmac_secret_token")
        hmac_srv.stop_requested = True
        with socket.create_connection(("127.0.0.1", hmac_port), timeout=2.0) as s_stop:
            nonce_stop = _recv_frame(s_stop)["nonce"]
            dig_stop = hmac_mod.new(hmac_secret.encode("utf-8"), nonce_stop.encode("utf-8"), hashlib.sha256).hexdigest()
            _send_frame(s_stop, {"hmac": dig_stop})
            assert _recv_frame(s_stop)["ok"] is True
        hmac_cli.close()
    finally:
        hmac_srv.shutdown()
        hmac_srv.server_close()

    # Server with cert/key only (no CA) & client with CA only (no cert/key) for 292->295 & 333->335
    tls_srv = MT5AuthenticatedRpcServer(
        ("127.0.0.1", 0),
        _FakeMT5(),
        secret=hmac_secret,
        tls_cert=srv_cert_pem,
        tls_key=srv_key_pem,
        timeout=2.0,
    )
    tls_port = tls_srv.server_address[1]
    t_tls = threading.Thread(target=tls_srv.serve_forever, daemon=True)
    t_tls.start()
    try:
        tls_cli = MT5AuthenticatedRpcClient("127.0.0.1", tls_port, secret=hmac_secret, tls_ca=ca_pem, timeout=2.0)
        assert tls_cli.account_info().login == 100
        tls_cli.close()
    finally:
        tls_srv.shutdown()
        tls_srv.server_close()

    # Handler edge paths: non-MT5AuthenticatedRpcServer, no auth mechanism active, missing cert, missing nonce, sock.close OSError
    h_non_srv = _MT5RpcHandler.__new__(_MT5RpcHandler)
    h_non_srv.server = SimpleNamespace()
    h_non_srv.handle()

    s1, s2 = socket.socketpair()
    try:
        h_no_auth = _MT5RpcHandler.__new__(_MT5RpcHandler)
        h_no_auth.request = s1
        h_no_auth.server = srv
        srv.secret = ""
        srv.require_client_cert = True
        s2.settimeout(2.0)
        # Missing client cert on non-SSLSocket (lines 226-229)
        t_h = threading.Thread(target=h_no_auth.handle, daemon=True)
        t_h.start()
        _recv_frame(s2)  # nonce
        _send_frame(s2, {"mtls": True})
        assert "certificate required" in _recv_frame(s2)["error"]
        t_h.join(timeout=2.0)
    finally:
        s1.close()
        s2.close()

    s3, s4 = socket.socketpair()
    try:
        h_none = _MT5RpcHandler.__new__(_MT5RpcHandler)
        h_none.request = s3
        h_none.server = srv
        srv.secret = ""
        srv.require_client_cert = False
        s4.settimeout(2.0)
        t_h2 = threading.Thread(target=h_none.handle, daemon=True)
        t_h2.start()
        _recv_frame(s4)  # nonce
        _send_frame(s4, {})
        assert "No authentication mechanism active" in _recv_frame(s4)["error"]
        t_h2.join(timeout=2.0)
    finally:
        s3.close()
        s4.close()

    # Handler exception inside handle() (outer except)
    h_boom = _MT5RpcHandler.__new__(_MT5RpcHandler)
    h_boom.server = srv
    h_boom.request = SimpleNamespace(
        settimeout=lambda _t: None, sendall=MagicMock(side_effect=RuntimeError("bad sock"))
    )
    h_boom.handle()

    # Client connect() missing nonce & close OSError
    bad_sock = MagicMock()
    bad_sock.close.side_effect = OSError("sock close err")
    monkeypatch.setattr(socket, "create_connection", lambda *_a, **_kw: bad_sock)
    monkeypatch.setattr(rpc_mod, "_recv_frame", lambda _s: {"nonce": ""})
    with pytest.raises(MT5RpcAuthError, match="Missing challenge nonce"):
        MT5AuthenticatedRpcClient("127.0.0.1", 18812, secret="1234567890abcdef")

    # main() & __main__ entrypoint via runpy (covers lines 404-423)
    fake_mt5_mod = SimpleNamespace(initialize=lambda **_kw: True)
    monkeypatch.setitem(sys.modules, "MetaTrader5", fake_mt5_mod)
    monkeypatch.setenv("MT5_RPC_SECRET", "1234567890abcdef")
    monkeypatch.setattr(sys, "argv", ["mt5_rpc_bridge", "--host", "127.0.0.1", "--port", "0"])

    class _QuickServer:
        def __init__(self, *_a: object, **_kw: object) -> None:
            pass

        def serve_forever(self) -> None:
            raise KeyboardInterrupt

        def server_close(self) -> None:
            return None

    monkeypatch.setattr(rpc_mod, "MT5AuthenticatedRpcServer", _QuickServer)
    assert rpc_mod.main() == 0

    with pytest.MonkeyPatch.context() as mp:
        mp.setattr(sys, "argv", ["mt5_rpc_bridge", "--host", "127.0.0.1", "--port", "0"])

        def _fake_serve(self: object) -> None:
            raise KeyboardInterrupt

        mp.setattr(socketserver.BaseServer, "serve_forever", _fake_serve)
        with pytest.raises(SystemExit) as exc_info:
            runpy.run_module("monika.infrastructure.brokers.mt5_rpc_bridge", run_name="__main__")
        assert exc_info.value.code == 0


# ---------------------------------------------------------------------------
# 3. IBKRBrokerAdapter & _ibkr_execution_helpers full coverage
# ---------------------------------------------------------------------------


@pytest.mark.asyncio
async def test_ibkr_adapter_and_helpers_full_coverage(monkeypatch: pytest.MonkeyPatch) -> None:
    # Port range validation & live port guard
    bad_port = IBKRBrokerAdapter(port=70000)
    assert await bad_port.connect() is False
    with pytest.raises(ValueError, match="Invalid IBKR port"):
        bad_port.validate_port_safety()
    live_port = IBKRBrokerAdapter(port=7496, allow_live_ports=False)
    with pytest.raises(PermissionError, match="Refusing IBKR live port"):
        live_port.validate_port_safety()

    # _ensure_ib via client_factory, backend.IB(), and missing backend RuntimeError
    made_client = SimpleNamespace(isConnected=lambda: False)
    via_factory = IBKRBrokerAdapter(client_factory=lambda: made_client)
    assert via_factory._ensure_ib() is made_client

    fake_backend = SimpleNamespace(
        IB=lambda: SimpleNamespace(isConnected=lambda: True, managedAccounts=lambda: ["DU1"]),
        Crypto=lambda sym, ex, cur: SimpleNamespace(symbol=sym, secType="CRYPTO", ex=ex, cur=cur, conId=101),
        Index=lambda sym, ex, cur: SimpleNamespace(symbol=sym, secType="IND", ex=ex, cur=cur, conId=102),
        MarketOrder=lambda act, qty: SimpleNamespace(orderType="MKT", action=act, totalQuantity=qty),
        LimitOrder=lambda act, qty, lmt: SimpleNamespace(orderType="LMT", action=act, totalQuantity=qty, lmtPrice=lmt),
        StopOrder=lambda act, qty, stp: SimpleNamespace(orderType="STP", action=act, totalQuantity=qty, auxPrice=stp),
    )
    via_backend = IBKRBrokerAdapter(backend_module=fake_backend, account="DU999")
    assert await via_backend.ensure_connected() is True
    assert await via_backend.ensure_connected() is True

    monkeypatch.setitem(sys.modules, "ib_async", None)
    monkeypatch.setitem(sys.modules, "ib_insync", None)
    no_backend = IBKRBrokerAdapter()
    with pytest.raises(RuntimeError, match="Neither 'ib_async' nor 'ib_insync'"):
        no_backend._ensure_ib()

    # connect() when connectAsync completes with isConnected() False vs exception
    conn_false_ib = SimpleNamespace(
        isConnected=MagicMock(side_effect=[False, False]),
        connectAsync=AsyncMock(return_value=None),
    )
    assert await IBKRBrokerAdapter(ib_client=conn_false_ib).connect() is False

    conn_err_ib = SimpleNamespace(
        isConnected=MagicMock(return_value=False),
        connectAsync=AsyncMock(side_effect=RuntimeError("connect err")),
    )
    assert await IBKRBrokerAdapter(ib_client=conn_err_ib).connect() is False

    # disconnect() branches: _ib is None, cancelMktData raises, isConnected False
    await IBKRBrokerAdapter().disconnect()
    disc_ib = SimpleNamespace(
        isConnected=lambda: False,
        cancelMktData=MagicMock(side_effect=RuntimeError("cancel mkt err")),
        disconnect=MagicMock(),
    )
    disc_adapter = IBKRBrokerAdapter(ib_client=disc_ib)
    disc_adapter._active_tickers["EURUSD"] = ("c1", "t1")
    await disc_adapter.disconnect()
    disc_ib.disconnect.assert_not_called()

    # Contract builders: Crypto, Index, CFD, Stock with backend and fallback, plus _deterministic_position_ticket
    assert ibkr_mod._deterministic_position_ticket("DU1", 555, "EURUSD", "CASH") == 555
    assert ibkr_mod._deterministic_position_ticket("DU1", None, "EURUSD", "CASH") > 0
    assert via_backend._build_unqualified_contract("BTCUSD")[1].secType == "CRYPTO"
    assert via_backend._build_unqualified_contract("US500")[1].symbol == "SPX"
    assert via_backend._build_unqualified_contract("XAUUSD")[1].secType == "CFD"
    assert via_backend._build_unqualified_contract("AAPL")[1].secType == "STK"
    assert no_backend._build_unqualified_contract("ETHUSD")[1].secType == "CRYPTO"
    assert no_backend._build_unqualified_contract("NAS100")[1].symbol == "NDX"
    assert no_backend._build_unqualified_contract("XAGUSD")[1].secType == "CFD"
    assert no_backend._build_unqualified_contract("MSFT")[1].secType == "STK"

    # _qualify_contract failures (empty & invalid conId)
    bad_qual_ib = SimpleNamespace(
        qualifyContractsAsync=AsyncMock(side_effect=[[], [SimpleNamespace(conId=0)]]),
    )
    bad_qual_adapter = IBKRBrokerAdapter(ib_client=bad_qual_ib)
    with pytest.raises(ValueError, match="empty"):
        await bad_qual_adapter._qualify_contract("EURUSD")
    with pytest.raises(ValueError, match="conId"):
        await bad_qual_adapter._qualify_contract("EURUSD")

    # _register_active_ticker move_to_end, eviction with _ib None, eviction cancel error
    ev_ib = SimpleNamespace(cancelMktData=MagicMock(side_effect=RuntimeError("evict err")))
    ev_adapter = IBKRBrokerAdapter(ib_client=ev_ib, max_active_tickers=1)
    ev_adapter._register_active_ticker("EURUSD", "c1", "t1")
    ev_adapter._register_active_ticker("EURUSD", "c1", "t1b")
    ev_adapter._register_active_ticker("GBPUSD", "c2", "t2")
    ev_adapter._ib = None
    ev_adapter._register_active_ticker("USDJPY", "c3", "t3")

    # _make_ib_order with backend MarketOrder, LimitOrder, StopOrder, and unknown fallback + account
    assert via_backend._make_ib_order(order_type="MKT", action="BUY", quantity=1).account == "DU999"
    assert via_backend._make_ib_order(order_type="LMT", action="BUY", quantity=1, limit_price=1.1).orderType == "LMT"
    assert via_backend._make_ib_order(order_type="STP", action="BUY", quantity=1, stop_price=1.2).orderType == "STP"
    assert via_backend._make_ib_order(order_type="OCA", action="BUY", quantity=1).orderType == "OCA"

    # get_tick: disconnected, cached active ticker, polling loop -> timeout, exception
    real_sleep = asyncio.sleep

    async def _fast_yield(_sec: float) -> None:
        await real_sleep(0)

    monkeypatch.setattr(asyncio, "sleep", _fast_yield)
    assert (await IBKRBrokerAdapter().get_tick("EURUSD"))["status"] == "ibkr_disconnected"

    tick_obj = SimpleNamespace(bid=None, ask=None, last=None, time=None)
    tick_ib = SimpleNamespace(
        isConnected=lambda: True,
        qualifyContractsAsync=AsyncMock(return_value=[SimpleNamespace(conId=11, symbol="EURUSD", secType="CASH")]),
        reqMktData=MagicMock(return_value=tick_obj),
        cancelMktData=MagicMock(),
    )
    tick_adapter = IBKRBrokerAdapter(ib_client=tick_ib, timeout_seconds=1.0)
    tick_adapter._connected = True
    tick_adapter.timeout_seconds = 0.01
    invalid_q = await tick_adapter.get_tick("EURUSD")
    assert invalid_q["status"] == "invalid_quote"
    # Second call hits cached_entry in _active_tickers (lines 379-380)
    tick_obj.bid = 1.1000
    tick_obj.ask = 1.1002
    valid_q = await tick_adapter.get_tick("EURUSD")
    assert valid_q["status"] == "success"

    tick_ib.qualifyContractsAsync = AsyncMock(side_effect=RuntimeError("qual boom"))
    err_q = await tick_adapter.get_tick("GBPUSD")
    assert "qual boom" in err_q["error"]

    # Execution helpers: disconnected paths
    dis_adapter = IBKRBrokerAdapter()
    assert (await dis_adapter.submit_order({"symbol": "EURUSD", "direction": "buy", "volume": 0.1}))["success"] is False
    assert await dis_adapter.cancel_order("123") is False
    with pytest.raises(BrokerQueryError):
        await dis_adapter.get_orders()
    with pytest.raises(BrokerQueryError):
        await dis_adapter.get_positions()
    with pytest.raises(BrokerQueryError):
        await dis_adapter.get_account_info()

    # Connected helper edge paths
    class _FakeTrade:
        def __init__(self, order_id: int, status: str, filled: float = 0.0, avg: float = 0.0, perm: int = 0) -> None:
            self.order = SimpleNamespace(
                orderId=order_id,
                permId=perm,
                orderRef="",
                action="BUY",
                orderType="MKT",
                totalQuantity=1000.0,
                lmtPrice=0.0,
                auxPrice=0.0,
            )
            self.orderStatus = SimpleNamespace(status=status, filled=filled, avgFillPrice=avg)

        def isDone(self) -> bool:
            return self.orderStatus.status in ("Filled", "Cancelled")

    helper_ib = SimpleNamespace(
        isConnected=lambda: True,
        qualifyContractsAsync=AsyncMock(return_value=[SimpleNamespace(conId=77, symbol="EURUSD", secType="CASH")]),
        placeOrder=MagicMock(return_value=_FakeTrade(10, "Filled", 10000.0, 1.1005, perm=7010)),
        openTrades=MagicMock(return_value=[SimpleNamespace(order=None), _FakeTrade(11, "Submitted")]),
        cancelOrder=MagicMock(),
        positions=MagicMock(
            return_value=[
                SimpleNamespace(
                    contract=SimpleNamespace(symbol="EURUSD", secType="CASH", conId=77), position=0.0, account="A"
                ),
                SimpleNamespace(
                    contract=SimpleNamespace(symbol="UNKNWN_X", secType="STK", conId=88),
                    position=5.0,
                    account="A",
                    avgCost=10.0,
                ),
            ]
        ),
        accountSummary=MagicMock(
            return_value=[
                SimpleNamespace(tag="AccountType", value="MARGIN"),
                SimpleNamespace(tag="NetLiquidation", value="nan"),
                SimpleNamespace(tag="AvailableFunds", value="1000.0"),
            ]
        ),
    )
    h_adapter = IBKRBrokerAdapter(ib_client=helper_ib, fill_wait_timeout_seconds=0.5)
    h_adapter._connected = True
    h_adapter.fill_wait_timeout_seconds = 0.01

    # Invalid direction & zero units
    assert (await h_adapter.submit_order({"symbol": "EURUSD", "direction": "hold", "volume": 0.1}))["success"] is False
    with monkeypatch.context() as mp_cs:
        mp_cs.setattr(ibkr_mod, "_get_contract_size", lambda _s: 0.0)
        assert (await h_adapter.submit_order({"symbol": "EURUSD", "direction": "buy", "volume": 0.1}))[
            "success"
        ] is False

    # Limit & Stop missing positive price, require_bracket_sl fail-closed, invalid SL, valid Limit + Stop, child orderId==0
    assert (
        await h_adapter.submit_order(
            {"symbol": "EURUSD", "direction": "buy", "order_type": "MARKET", "volume": 0.1, "price": 1.10}
        )
    )["success"] is False
    assert (
        await h_adapter.submit_order(
            {"symbol": "EURUSD", "direction": "buy", "order_type": "MARKET", "volume": 0.1, "price": 1.10}, sl=1.20
        )
    )["success"] is False
    assert (
        await h_adapter.submit_order(
            {"symbol": "EURUSD", "direction": "buy", "order_type": "LIMIT", "volume": 0.1}, sl=1.09
        )
    )["success"] is False
    assert (
        await h_adapter.submit_order(
            {"symbol": "EURUSD", "direction": "buy", "order_type": "STOP", "volume": 0.1}, sl=1.09
        )
    )["success"] is False

    h_adapter.require_bracket_sl = False
    helper_ib.placeOrder = MagicMock(
        side_effect=[
            _FakeTrade(20, "Submitted", 0.0, 0.0, perm=7020),
            _FakeTrade(0, "Submitted"),  # child orderId == 0 branch
            _FakeTrade(25, "Submitted", 0.0, 1.09, perm=7025),  # LIMIT without children
        ]
    )
    stp_res = await h_adapter.submit_order(
        {
            "symbol": "EURUSD",
            "direction": "buy",
            "order_type": "STOP",
            "volume": 0.1,
            "price": 1.11,
            "client_order_id": "stp1",
        },
        tp=1.12,
    )
    assert stp_res["success"] is True
    lmt_res = await h_adapter.submit_order(
        {"symbol": "EURUSD", "direction": "sell", "order_type": "LIMIT", "volume": 0.1, "price": 1.12}
    )
    assert lmt_res["success"] is True

    # Timeout with filled_lots <= 0 (ambiguous)
    zero_fill_trade = _FakeTrade(26, "PendingSubmit", filled=0.0, avg=0.0, perm=7026)
    helper_ib.placeOrder = MagicMock(return_value=zero_fill_trade)
    to_zero = await h_adapter.submit_order(
        {"symbol": "EURUSD", "direction": "buy", "order_type": "MARKET", "volume": 0.1, "price": 1.10}
    )
    assert to_zero["status"] == "AMBIGUOUS_RECONCILE_REQUIRED"

    # parent_id <= 0 with children -> RuntimeError caught
    h_adapter.require_bracket_sl = True
    helper_ib.placeOrder = MagicMock(return_value=_FakeTrade(0, "Submitted"))
    assert (
        await h_adapter.submit_order(
            {"symbol": "EURUSD", "direction": "buy", "order_type": "MARKET", "volume": 0.1, "price": 1.10},
            sl=1.09,
        )
    )["success"] is False

    # Fill wait timeout with partial fill (filled_lots > 0 -> falls through line 186->198)
    partial_trade = _FakeTrade(21, "PreSubmitted", filled=5000.0, avg=1.1001, perm=7021)
    helper_ib.placeOrder = MagicMock(side_effect=[partial_trade, _FakeTrade(22, "Submitted")])
    part_res = await h_adapter.submit_order(
        {"symbol": "EURUSD", "direction": "buy", "order_type": "MARKET", "volume": 0.1, "price": 1.10},
        sl=1.09,
    )
    assert part_res["success"] is True

    # Cancelled terminal status
    helper_ib.placeOrder = MagicMock(side_effect=[_FakeTrade(23, "Cancelled"), _FakeTrade(24, "Submitted")])
    canc_res = await h_adapter.submit_order(
        {"symbol": "EURUSD", "direction": "buy", "order_type": "MARKET", "volume": 0.1, "price": 1.10},
        sl=1.09,
    )
    assert canc_res["success"] is False

    # cancel_order success, non-matching then False, plus exception
    assert await h_adapter.cancel_order("11") is True
    assert await h_adapter.cancel_order("99999") is False
    helper_ib.openTrades = MagicMock(side_effect=RuntimeError("trades boom"))
    assert await h_adapter.cancel_order("11") is False

    # connect() returning True logs managedAccounts (266-268) & disconnect() with isConnected=True calls ib.disconnect() (283-284)
    conn_true_ib = SimpleNamespace(
        isConnected=MagicMock(side_effect=[False, True, True]),
        connectAsync=AsyncMock(return_value=None),
        managedAccounts=MagicMock(return_value=["DU123"]),
        disconnect=MagicMock(),
    )
    conn_true_adapter = IBKRBrokerAdapter(ib_client=conn_true_ib)
    assert await conn_true_adapter.connect() is True
    await conn_true_adapter.disconnect()
    conn_true_ib.disconnect.assert_called_once()

    # Fill wait timeout with zero entry_ref and zero avgFillPrice (219->223)
    zero_px_trade = _FakeTrade(25, "Submitted", filled=0.0, avg=0.0, perm=7025)
    helper_ib.placeOrder = MagicMock(return_value=zero_px_trade)
    zero_px_res = await h_adapter.submit_order(
        {"symbol": "EURUSD", "direction": "buy", "order_type": "MARKET", "volume": 0.1, "price": 0.0}
    )
    assert zero_px_res["slippage_pips"] == 0.0

    # close_position missing & success (using EURUSD known pip/contract spec)
    assert (await h_adapter.close_position(999999))["success"] is False
    helper_ib.positions = MagicMock(
        return_value=[
            SimpleNamespace(
                contract=SimpleNamespace(symbol="EURUSD", secType="CASH", conId=88),
                position=5000.0,
                account="A",
                avgCost=1.10,
            ),
            SimpleNamespace(
                contract=SimpleNamespace(symbol="TOTALLY_UNKNOWN_XYZ", secType="STK", conId=89),
                position=5.0,
                account="A",
                avgCost=10.0,
            ),
        ]
    )
    helper_ib.placeOrder = MagicMock(return_value=_FakeTrade(40, "Filled", 2000.0, 1.1005, perm=7040))
    close_ok = await h_adapter.close_position(88, lots=0.02)
    assert close_ok["success"] is True

    # Remove EURUSD non-zero before get_positions check so TOTALLY_UNKNOWN_XYZ fallback executes cleanly
    helper_ib.positions = MagicMock(
        return_value=[
            SimpleNamespace(
                contract=SimpleNamespace(symbol="EURUSD", secType="CASH", conId=77),
                position=0.0,
                account="A",
            ),
            SimpleNamespace(
                contract=SimpleNamespace(symbol="TOTALLY_UNKNOWN_XYZ", secType="STK", conId=89),
                position=5.0,
                account="A",
                avgCost=10.0,
            ),
        ]
    )

    # get_orders with symbol filter & exception
    t_eur = _FakeTrade(30, "Submitted")
    t_eur.contract = SimpleNamespace(symbol="EURUSD")
    t_gbp = _FakeTrade(31, "Submitted")
    t_gbp.contract = SimpleNamespace(symbol="GBPUSD")
    helper_ib.openTrades = MagicMock(return_value=[t_eur, t_gbp])
    eur_orders = await h_adapter.get_orders(symbol="EURUSD")
    assert len(eur_orders) == 1
    assert eur_orders[0]["symbol"] == "EURUSD"
    helper_ib.openTrades = MagicMock(side_effect=RuntimeError("orders boom"))
    with pytest.raises(BrokerQueryError):
        await h_adapter.get_orders()

    # get_positions (0 pos skipped, unknown spec fallback) + exception
    pos_res = await h_adapter.get_positions()
    assert len(pos_res) == 1
    assert pos_res[0]["symbol"] == "TOTALLY_UNKNOWN_XYZ"
    helper_ib.positions = MagicMock(side_effect=RuntimeError("pos boom"))
    with pytest.raises(BrokerQueryError):
        await h_adapter.get_positions()

    # get_account_info (non-float + nan skipped) + exception
    acc_res = await h_adapter.get_account_info()
    assert acc_res["free_margin"] == 1000.0
    helper_ib.accountSummary = MagicMock(side_effect=RuntimeError("acc boom"))
    with pytest.raises(BrokerQueryError):
        await h_adapter.get_account_info()
    assert isinstance(ibkr_helpers.submit_order.__name__, str)
