"""
Broker Adapter Settings Factory.
Isolated above concrete broker adapters to preserve a strict acyclic module DAG.
"""

from __future__ import annotations

import os
from typing import Any, Optional

from monika.core.config.settings import resolve_execution_adapter_type
from monika.infrastructure.brokers.broker_adapter import BrokerAdapter
from monika.infrastructure.brokers.mt5_remote_gateway_adapter import MT5RemoteGatewayAdapter


def create_broker_adapter_from_settings(settings: Optional[dict[str, Any]]) -> Optional[BrokerAdapter]:
    """
    Canonical factory for instantiating BrokerAdapter based on execution configuration.
    Supports ``remote_gateway`` and ``ibkr`` / ``interactive_brokers``, returning ``None``
    for default MT5 / paper routing handled by ExecutionService.
    """
    if not isinstance(settings, dict):
        return None
    exec_cfg = settings.get("execution", {}) if isinstance(settings, dict) else {}
    adapter_type = resolve_execution_adapter_type(settings, default="live")
    if adapter_type == "remote_gateway":
        gateway_url = (
            exec_cfg.get("remote_gateway_url")
            or exec_cfg.get("gateway_url")
            or os.getenv("EXECUTION_SERVICE_URL")
            or os.getenv("MT5_GATEWAY_URL")
            or "http://127.0.0.1:8080"
        )
        api_token = (
            exec_cfg.get("remote_gateway_token")
            or exec_cfg.get("api_token")
            or os.getenv("EXECUTION_SERVICE_AUTH_TOKEN")
            or os.getenv("MT5_GATEWAY_TOKEN")
        )
        return MT5RemoteGatewayAdapter(gateway_url=gateway_url, api_token=api_token)
    if adapter_type in ("ibkr", "interactive_brokers"):
        from monika.infrastructure.brokers.ibkr_adapter import IBKRBrokerAdapter

        ibkr_cfg = exec_cfg.get("ibkr") or {}
        if not isinstance(ibkr_cfg, dict):
            ibkr_cfg = {}
        env_port = os.getenv("IBKR_PORT", "").strip()
        env_cid = os.getenv("IBKR_CLIENT_ID", "").strip()
        return IBKRBrokerAdapter(
            host=str(ibkr_cfg.get("host") or os.getenv("IBKR_HOST") or "127.0.0.1"),
            port=int(ibkr_cfg.get("port") or (int(env_port) if env_port else 7497)),
            client_id=int(ibkr_cfg.get("client_id") or (int(env_cid) if env_cid else 1)),
            account=str(ibkr_cfg.get("account") or os.getenv("IBKR_ACCOUNT") or ""),
            timeout_seconds=float(ibkr_cfg.get("timeout_seconds", 15.0)),
            fill_wait_timeout_seconds=float(ibkr_cfg.get("fill_wait_timeout_seconds", 10.0)),
            allow_live_ports=bool(ibkr_cfg.get("allow_live_ports", False)),
            require_bracket_sl=bool(ibkr_cfg.get("require_bracket_sl", True)),
            max_active_tickers=int(ibkr_cfg.get("max_active_tickers", 32)),
        )
    return None


__all__ = ["create_broker_adapter_from_settings"]
