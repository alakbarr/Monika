"""Isolated child-process entrypoint executing synchronous MetaTrader5 C-API calls."""

from __future__ import annotations

import logging
import os
from pathlib import Path
import sys
from typing import Any, Callable, Optional


class _CaptureLogHandler(logging.Handler):
    """In-memory per-call log capture forwarding child log records back to parent."""

    def __init__(self) -> None:
        super().__init__()
        self.records: list[tuple[str, int, str]] = []

    def emit(self, record: logging.LogRecord) -> None:
        self.records.append((record.name, record.levelno, self.format(record)))


def _ping() -> str:
    return "pong"


def build_op_registry() -> dict[str, Callable[..., Any]]:
    """Return the strict allowlist of synchronous MT5 operations permitted in worker."""
    from monika.infrastructure.brokers.mt5 import _pending_ops, order_ops, primitives
    from monika.infrastructure.data_ingestion.sources import vix_mt5

    return {
        "__ping__": _ping,
        "_connect": primitives._connect,
        "_disconnect": primitives._disconnect,
        "_is_connected": primitives._is_connected,
        "_get_account_info": primitives._get_account_info,
        "_get_symbol_info": primitives._get_symbol_info,
        "_get_all_tradable_symbols": primitives._get_all_tradable_symbols,
        "_get_last_tick": primitives._get_last_tick,
        "_get_terminal_info": primitives._get_terminal_info,
        "_copy_rates_from_pos": primitives._copy_rates_from_pos,
        "_copy_rates_range": primitives._copy_rates_range,
        "_copy_ticks_range": primitives._copy_ticks_range,
        "_calculate_dom_vwap": primitives._calculate_dom_vwap,
        "_market_book_add": primitives._market_book_add,
        "_market_book_get": primitives._market_book_get,
        "_market_book_release": primitives._market_book_release,
        "_capture_chart_screenshot": primitives._capture_chart_screenshot,
        "_calc_margin_sync": primitives._calc_margin_sync,
        "_fetch_ticks_sync": primitives._fetch_ticks_sync_worker,
        "_probe_broker_ticks": primitives._probe_broker_ticks,
        "_place_order": order_ops._place_order,
        "_modify_position": order_ops._modify_position,
        "_modify_pending_order": _pending_ops._modify_pending_order,
        "_close_position": order_ops._close_position,
        "_cancel_order": order_ops._cancel_order,
        "_get_open_positions": order_ops._get_open_positions,
        "_get_orders": order_ops._get_orders,
        "_get_deal_history": order_ops._get_deal_history,
        "_get_order_history": order_ops._get_order_history,
        "_probe_vix_sync": vix_mt5._probe_vix_sync,
    }


def _current_trade_mode() -> Optional[int]:
    from monika.infrastructure.brokers.mt5 import primitives

    raw = getattr(primitives, "_LAST_CONNECTED_TRADE_MODE", None)
    return int(raw) if isinstance(raw, int) and not isinstance(raw, bool) else None


def run_worker_loop(
    in_stream: Any,
    out_stream: Any,
    ops: dict[str, Callable[..., Any]],
    *,
    log_capture: Optional[_CaptureLogHandler] = None,
    trade_mode_reader: Callable[[], Optional[int]] = _current_trade_mode,
) -> None:
    """Process length-prefixed IPC frames sequentially until EOF or __shutdown__."""
    from monika.infrastructure.brokers.mt5._ipc_protocol import (
        decode_value,
        encode_value,
        read_frame,
        write_frame,
    )

    while True:
        try:
            req, blobs = read_frame(in_stream)
        except EOFError:
            break

        req_id = req.get("id")
        op = str(req.get("op") or "")
        if op == "__shutdown__":
            if "_disconnect" in ops:
                try:
                    ops["_disconnect"]()
                except Exception as disc_err:
                    if log_capture is not None:
                        log_capture.records.append(("TradingAgent.MT5", logging.DEBUG, f"disconnect error: {disc_err}"))
            write_frame(
                out_stream,
                {"id": req_id, "ok": True, "result": True, "logs": [], "trade_mode": None},
            )
            break

        if log_capture is not None:
            log_capture.records.clear()

        fn = ops.get(op)
        if fn is None:
            write_frame(
                out_stream,
                {
                    "id": req_id,
                    "ok": False,
                    "err_type": "ValueError",
                    "err_msg": f"Operation {op!r} is not allowlisted on MT5 worker",
                    "logs": list(log_capture.records) if log_capture is not None else [],
                    "trade_mode": trade_mode_reader(),
                },
            )
            continue

        raw_args = req.get("args") or []
        raw_kwargs = req.get("kwargs") or {}
        args = [decode_value(a, blobs) for a in raw_args]
        kwargs = {str(k): decode_value(v, blobs) for k, v in raw_kwargs.items()}
        out_blobs: list[bytes] = []
        try:
            res = fn(*args, **kwargs)
            encoded = encode_value(res, out_blobs)
            write_frame(
                out_stream,
                {
                    "id": req_id,
                    "ok": True,
                    "result": encoded,
                    "blob_sizes": [len(b) for b in out_blobs],
                    "logs": list(log_capture.records) if log_capture is not None else [],
                    "trade_mode": trade_mode_reader(),
                },
                out_blobs,
            )
        except Exception as exc:
            write_frame(
                out_stream,
                {
                    "id": req_id,
                    "ok": False,
                    "err_type": type(exc).__name__,
                    "err_msg": str(exc),
                    "logs": list(log_capture.records) if log_capture is not None else [],
                    "trade_mode": trade_mode_reader(),
                },
            )


def main() -> None:
    """Isolate stdin/stdout pipes before running the MT5 worker RPC loop."""
    src_root = str(Path(__file__).resolve().parents[4])
    if src_root not in sys.path:
        sys.path.insert(0, src_root)

    rpc_in_fd = os.dup(0)
    rpc_out_fd = os.dup(1)
    os.dup2(2, 1)
    sys.stdout = sys.stderr

    in_stream = os.fdopen(rpc_in_fd, "rb", buffering=0)
    out_stream = os.fdopen(rpc_out_fd, "wb", buffering=0)

    log_capture = _CaptureLogHandler()
    log_capture.setFormatter(logging.Formatter("%(message)s"))
    root_log = logging.getLogger()
    root_log.handlers.clear()
    root_log.addHandler(log_capture)
    root_log.setLevel(logging.INFO)

    try:
        ops = build_op_registry()
        run_worker_loop(in_stream, out_stream, ops, log_capture=log_capture)
    finally:
        for stream in (in_stream, out_stream):
            try:
                stream.close()
            except (OSError, ValueError) as exc:
                logging.getLogger(__name__).debug("MT5 worker stream close skipped: %s", exc)


if __name__ == "__main__":
    main()
