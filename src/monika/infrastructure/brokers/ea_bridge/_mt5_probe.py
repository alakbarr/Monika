"""Isolated subprocess MetaTrader 5 terminal exposure & authorization probe.

Runs out-of-process so calling `MetaTrader5.initialize()` and `MetaTrader5.shutdown()`
never mutates or tears down the parent daemon's process-global MT5 IPC session.
"""

from __future__ import annotations

import argparse
import json
import logging
import os
import sys
from typing import Any, Optional

from monika.core.paths import load_monika_dotenv

logger = logging.getLogger("TradingAgent.Broker.Mt5Probe")


def _resolve_credentials() -> tuple[int, str, str]:
    from monika.core.security.credential_vault import vault

    load_monika_dotenv()
    raw_acc = vault.get_secret("MT5_ACCOUNT") or os.getenv("MT5_ACCOUNT", "0")
    try:
        account = int(str(raw_acc).strip() or "0")
    except ValueError:
        account = 0
    password = str(vault.get_secret("MT5_PASSWORD") or os.getenv("MT5_PASSWORD", ""))
    server = str(vault.get_secret("MT5_SERVER") or os.getenv("MT5_SERVER", "")).strip()
    return account, password, server


def probe_terminal_state(
    *,
    terminal_exe: str,
    reauth: bool = False,
    mt5_mod: Optional[Any] = None,
) -> dict[str, Any]:
    """Connect to a specific `terminal64.exe` path, query open exposure, and shut down IPC."""
    if mt5_mod is None:
        try:
            import MetaTrader5 as _mt5

            mt5_mod = _mt5
        except ImportError as exc:
            return {"ok": False, "error": f"MetaTrader5 package unavailable: {exc}"}

    init_kwargs: dict[str, Any] = {}
    clean_exe = (terminal_exe or "").strip()
    if clean_exe:
        init_kwargs["path"] = clean_exe

    account, password, server = _resolve_credentials()
    initialized = False
    try:
        if not mt5_mod.initialize(**init_kwargs):
            last_err = mt5_mod.last_error()
            err_code = last_err[0] if isinstance(last_err, tuple) and last_err else None
            if (err_code == -6 or reauth) and account > 0 and password and server:
                if not mt5_mod.initialize(**{**init_kwargs, "login": account, "password": password, "server": server}):
                    return {"ok": False, "error": f"initialize failed: {mt5_mod.last_error()}"}
            else:
                return {"ok": False, "error": f"initialize failed: {last_err}"}
        initialized = True

        if reauth and account > 0 and password and server:
            if not mt5_mod.login(account, password=password, server=server):
                return {"ok": False, "error": f"login failed: {mt5_mod.last_error()}"}

        info = mt5_mod.account_info()
        if info is None:
            return {"ok": False, "error": "account_info returned None"}

        pos_total = mt5_mod.positions_total()
        ord_total = mt5_mod.orders_total()
        if pos_total is None or ord_total is None:
            return {"ok": False, "error": "positions_total or orders_total returned None"}

        return {
            "ok": True,
            "login": int(getattr(info, "login", 0) or 0),
            "trade_mode": getattr(info, "trade_mode", None),
            "positions_total": int(pos_total),
            "orders_total": int(ord_total),
            "error": "",
        }
    except Exception as exc:
        return {"ok": False, "error": str(exc) or type(exc).__name__}
    finally:
        if initialized:
            try:
                mt5_mod.shutdown()
            except Exception as exc:
                logger.debug("Ignoring MT5 shutdown cleanup error: %s", exc)


def main(argv: Optional[list[str]] = None) -> int:
    parser = argparse.ArgumentParser(description="Isolated MT5 terminal exposure probe")
    parser.add_argument("--terminal-exe", default="", help="Path to target terminal64.exe")
    parser.add_argument("--reauth", action="store_true", help="Login using configured MT5 credentials")
    parsed = parser.parse_args(argv)
    payload = probe_terminal_state(terminal_exe=parsed.terminal_exe, reauth=parsed.reauth)
    sys.stdout.write(json.dumps(payload))
    return 0 if payload.get("ok") else 1


if __name__ == "__main__":
    raise SystemExit(main())
