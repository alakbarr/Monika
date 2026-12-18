"""
Low-level synchronous MT5 worker functions executed inside dedicated thread workers.
"""

import os
import sys
from datetime import datetime
from typing import Any, Optional

from .constants import MT5ProfileMismatchError, logger

_LAST_CONNECTED_TRADE_MODE: Optional[int] = None
_SELECTED_SYMBOLS: set[str] = set()


def _market_book_add(symbol: str) -> bool:
    try:
        import MetaTrader5 as _mt5

        mt5: Any = _mt5
        return bool(mt5.market_book_add(symbol))
    except Exception as e:
        logger.debug(f"market_book_add error for {symbol}: {e}")
        return False


def _market_book_get(symbol: str) -> Any:
    try:
        import MetaTrader5 as _mt5

        mt5: Any = _mt5
        return mt5.market_book_get(symbol)
    except Exception as e:
        logger.debug(f"market_book_get error for {symbol}: {e}")
        return None


def _market_book_release(symbol: str) -> bool:
    try:
        import MetaTrader5 as _mt5

        mt5: Any = _mt5
        return bool(mt5.market_book_release(symbol))
    except Exception as e:
        logger.debug(f"market_book_release error for {symbol}: {e}")
        return False


def _resolve_trade_mode_name(trade_mode: Any) -> str:
    """Resolve MT5 integer trade_mode code (0=DEMO, 1=CONTEST, 2=REAL) cleanly."""
    mode_names = {0: "DEMO", 1: "CONTEST", 2: "REAL"}
    return mode_names.get(int(trade_mode) if trade_mode is not None else -1, "UNKNOWN")


def _connect(path: str, account: int, password: str, server: str, expected_trade_mode: Optional[str] = None) -> bool:
    import MetaTrader5 as _mt5

    _SELECTED_SYMBOLS.clear()
    mt5: Any = _mt5
    logger.info(f"Initializing MT5: {path}")
    init_kwargs: dict[str, Any] = {}
    if path and (os.path.exists(path) or sys.platform == "win32"):
        init_kwargs["path"] = path
    elif path:
        logger.debug(f"Path '{path}' not found on host filesystem; connecting to running MT5 terminal instance.")

    if not mt5.initialize(**init_kwargs):
        init_err = mt5.last_error()
        err_code = init_err[0] if isinstance(init_err, tuple) and init_err else None
        if err_code == -6 and account > 0 and password and server:
            # Terminal left on unauthorized/stale session (-6): initialize directly with credentials
            auth_kwargs = {**init_kwargs, "login": account, "password": password, "server": server}
            if not mt5.initialize(**auth_kwargs):
                logger.error(f"MT5 initialize failed: {mt5.last_error()}")
                return False
        else:
            logger.error(f"MT5 initialize failed: {init_err}")
            return False
    if not mt5.login(account, password=password, server=server):
        logger.error(f"MT5 login failed: {mt5.last_error()}")
        mt5.shutdown()
        return False
    info = mt5.account_info()
    if info is None:
        logger.error("MT5 account_info() returned None after login")
        mt5.shutdown()
        return False

    # Account Login Pinning Assertion
    logged_login = getattr(info, "login", 0)
    if account > 0 and logged_login != account:
        err_msg = (
            f"MT5 Login Pinning Violation: Terminal active account is {logged_login}, "
            f"but configured account is {account}. Immediate shutdown to prevent profile mismatch."
        )
        logger.critical(err_msg)
        mt5.shutdown()
        raise MT5ProfileMismatchError(err_msg)

    # Trade Mode Hard Assertion (0=DEMO, 1=CONTEST, 2=REAL)
    target_mode = (expected_trade_mode or os.getenv("MT5_EXPECTED_TRADE_MODE", "")).strip().upper()
    if target_mode:
        trade_mode = getattr(info, "trade_mode", None)
        actual_mode = _resolve_trade_mode_name(trade_mode)
        if actual_mode != target_mode:
            err_msg = (
                f"MT5 Trade Mode Mismatch: Terminal is running in {actual_mode} mode (code={trade_mode}), "
                f"but expected {target_mode}! Immediate shutdown to prevent accidental live execution."
            )
            logger.critical(err_msg)
            mt5.shutdown()
            raise MT5ProfileMismatchError(err_msg)

    bal = getattr(info, "balance", 0.0) if info else 0.0
    curr = getattr(info, "currency", "USD") if info else "USD"
    global _LAST_CONNECTED_TRADE_MODE
    _LAST_CONNECTED_TRADE_MODE = getattr(info, "trade_mode", 0) if info else None

    logger.info(
        f"MT5 connected: {server} | Account {account} | "
        f"Balance={bal:.2f} {curr} | TradeMode={getattr(info, 'trade_mode', 'N/A')}"
    )
    return True


def _disconnect() -> None:
    global _LAST_CONNECTED_TRADE_MODE
    _LAST_CONNECTED_TRADE_MODE = None
    _SELECTED_SYMBOLS.clear()
    import MetaTrader5 as _mt5

    mt5: Any = _mt5
    mt5.shutdown()


def _is_connected(expected_account: int = 0, expected_trade_mode: str = "") -> bool:
    import MetaTrader5 as _mt5

    mt5: Any = _mt5
    info = mt5.account_info()
    if info is None:
        return False
    term_info_fn = getattr(mt5, "terminal_info", None)
    if callable(term_info_fn):
        term_info = term_info_fn()
        if term_info is not None and not bool(getattr(term_info, "connected", True)):
            return False
    if expected_account > 0:
        logged_login = int(getattr(info, "login", 0) or 0)
        if logged_login != expected_account:
            return False
    target_mode = (expected_trade_mode or "").strip().upper()
    if target_mode:
        actual_mode = _resolve_trade_mode_name(getattr(info, "trade_mode", None))
        if actual_mode != target_mode:
            return False
    return True


def _get_account_info() -> Any:
    import MetaTrader5 as _mt5

    mt5: Any = _mt5
    return mt5.account_info()


def _get_terminal_info() -> Any:
    import MetaTrader5 as _mt5

    mt5: Any = _mt5
    return mt5.terminal_info()


def _probe_broker_ticks() -> list[tuple[str, float]]:
    import MetaTrader5 as _mt5

    mt5: Any = _mt5
    results: list[tuple[str, float]] = []
    for sym in ("BTCUSD", "ETHUSD", "EURUSD", "GBPUSD", "USDJPY", "XAUUSD"):
        tick = mt5.symbol_info_tick(sym)
        tick_time = getattr(tick, "time", 0) if tick is not None else 0
        if isinstance(tick_time, (int, float)) and not isinstance(tick_time, bool) and tick_time > 0:
            results.append((sym, float(tick_time)))
    return results


def _fetch_ticks_sync_worker(symbols: list[str]) -> list[tuple[str, Any]]:
    results: list[tuple[str, Any]] = []
    for symbol in symbols:
        try:
            tick = _get_last_tick(symbol)
            if tick is not None:
                results.append((symbol, tick))
        except Exception as sym_err:
            logger.debug(f"[MT5TickPoller] Error sampling {symbol}: {sym_err}")
    return results


def _calc_margin_sync(
    symbol: str,
    action: str,
    lot: float,
    price: Optional[float] = None,
    broker_sym: Optional[str] = None,
) -> tuple[Optional[float], Optional[float]]:
    import MetaTrader5 as _mt5

    from .constants import _resolve_broker_symbol

    mt5: Any = _mt5
    eff_sym = broker_sym or _resolve_broker_symbol(symbol)
    action_type = mt5.ORDER_TYPE_BUY if action.lower() == "buy" else mt5.ORDER_TYPE_SELL
    px = price
    if not px or px <= 0:
        tk = mt5.symbol_info_tick(eff_sym)
        if tk:
            px = float(tk.ask if action.lower() == "buy" else tk.bid) or float(tk.last or 0.0)
    if not px or px <= 0:
        si = mt5.symbol_info(eff_sym)
        if si:
            px = float(getattr(si, "ask", 0.0) or getattr(si, "bid", 0.0) or getattr(si, "last", 0.0) or 0.0)
    if not px or px <= 0:
        d1 = mt5.copy_rates_from_pos(eff_sym, mt5.TIMEFRAME_D1, 0, 1)
        if d1 is not None and len(d1) > 0:
            px = float(d1[-1]["close"])
    if px and px > 0:
        val = mt5.order_calc_margin(action_type, eff_sym, float(lot), float(px))
        if val is not None and float(val) >= 0.0:
            return float(val), float(px)
    return None, px


def _resolve_and_select(mt5: Any, symbol: str) -> str:
    from .constants import _resolve_broker_symbol

    resolved = _resolve_broker_symbol(symbol)
    if resolved in _SELECTED_SYMBOLS:
        return resolved
    try:
        info = mt5.symbol_info(resolved)
        if info is None or not getattr(info, "visible", True):
            if mt5.symbol_select(resolved, True):
                _SELECTED_SYMBOLS.add(resolved)
        else:
            _SELECTED_SYMBOLS.add(resolved)
    except Exception as exc:
        import logging as _logging

        _logging.getLogger(__name__).debug("MT5 symbol selection cache update skipped for %s: %s", resolved, exc)
    return resolved


def _get_symbol_info(symbol: str) -> Any:
    import MetaTrader5 as _mt5

    mt5: Any = _mt5
    resolved = _resolve_and_select(mt5, symbol)
    return mt5.symbol_info(resolved)


def _get_all_tradable_symbols() -> list[dict[str, Any]]:
    import MetaTrader5 as _mt5

    mt5: Any = _mt5
    raw = mt5.symbols_get()
    if not raw:
        return []
    disabled_mode = getattr(mt5, "SYMBOL_TRADE_MODE_DISABLED", 0)
    out: list[dict[str, Any]] = []
    for item in raw:
        name = str(getattr(item, "name", "") or "").strip()
        if not name:
            continue
        trade_mode = getattr(item, "trade_mode", 4)
        if trade_mode == disabled_mode:
            continue
        out.append(
            {
                "name": name,
                "path": str(getattr(item, "path", "") or ""),
                "digits": int(getattr(item, "digits", 5) or 5),
                "point": float(getattr(item, "point", 0.00001) or 0.00001),
                "spread": int(getattr(item, "spread", 0) or 0),
                "trade_contract_size": float(getattr(item, "trade_contract_size", 100000.0) or 100000.0),
                "volume_min": float(getattr(item, "volume_min", 0.01) or 0.01),
                "volume_step": float(getattr(item, "volume_step", 0.01) or 0.01),
                "currency_base": str(getattr(item, "currency_base", "") or ""),
                "currency_profit": str(getattr(item, "currency_profit", "") or ""),
                "trade_mode": int(trade_mode) if isinstance(trade_mode, int) else 4,
                "visible": bool(getattr(item, "visible", True)),
            }
        )
    return out


def _tf_period_seconds(mt5: Any, tf: int) -> int:
    """Return timeframe duration in seconds for staleness comparison against live tick."""
    period_map = {
        getattr(mt5, "TIMEFRAME_M1", 1): 60,
        getattr(mt5, "TIMEFRAME_M5", 5): 300,
        getattr(mt5, "TIMEFRAME_M15", 15): 900,
        getattr(mt5, "TIMEFRAME_H1", 16385): 3600,
        getattr(mt5, "TIMEFRAME_H4", 16388): 14400,
        getattr(mt5, "TIMEFRAME_D1", 16408): 86400,
        getattr(mt5, "TIMEFRAME_W1", 32769): 604800,
    }
    return period_map.get(tf, 0)


def _rates_lag_behind_tick(rates: Any, tick: Any, period_sec: int) -> bool:
    """Detect stale local MT5 .hcc disk cache when latest bar lags tick.time by > 2 bar periods."""
    if period_sec <= 0 or tick is None:
        return False
    tick_time = getattr(tick, "time", None)
    if not isinstance(tick_time, (int, float)) or tick_time <= 0:
        return False
    try:
        last_bar_time = int(rates[-1]["time"])
    except IndexError, KeyError, TypeError, ValueError:
        return False
    return (int(tick_time) - last_bar_time) > (period_sec * 2)


def _copy_rates_from_pos(symbol: str, tf: int, start: int, count: int) -> Any:
    import time as _time
    import MetaTrader5 as _mt5

    mt5: Any = _mt5
    resolved = _resolve_and_select(mt5, symbol)
    t0 = _time.monotonic()
    rates = mt5.copy_rates_from_pos(resolved, tf, start, count)
    if rates is None or len(rates) == 0:
        _SELECTED_SYMBOLS.discard(resolved)
    first_elapsed = _time.monotonic() - t0
    if start == 0:
        tick = mt5.symbol_info_tick(resolved) if hasattr(mt5, "symbol_info_tick") else None
        needs_retry = (rates is None or len(rates) == 0) or _rates_lag_behind_tick(
            rates, tick, _tf_period_seconds(mt5, tf)
        )
        if needs_retry and first_elapsed < 5.0:
            _time.sleep(0.5)
            refreshed = mt5.copy_rates_from_pos(resolved, tf, start, count)
            if refreshed is not None and len(refreshed) > 0:
                return refreshed
    return rates


def _copy_rates_range(symbol: str, tf: int, date_from: Any, date_to: Any) -> Any:
    import MetaTrader5 as _mt5

    mt5: Any = _mt5
    resolved = _resolve_and_select(mt5, symbol)
    return mt5.copy_rates_range(resolved, tf, date_from, date_to)


def _get_last_tick(symbol: str) -> Any:
    import MetaTrader5 as _mt5

    mt5: Any = _mt5
    resolved = _resolve_and_select(mt5, symbol)
    tick = mt5.symbol_info_tick(resolved)
    if tick is None:
        _SELECTED_SYMBOLS.discard(resolved)
    return tick


def _copy_ticks_range(
    symbol: str,
    date_from: datetime,
    date_to: datetime,
    flags: int = 1,
    broker_utc_offset_seconds: int = 0,
) -> list[dict[str, Any]]:
    import MetaTrader5 as _mt5
    import pandas as pd

    mt5: Any = _mt5
    resolved = _resolve_and_select(mt5, symbol)
    from datetime import timedelta, timezone as _tz

    def _to_broker_naive(dt: datetime) -> datetime:
        dt_utc = dt.astimezone(_tz.utc) if dt.tzinfo is not None else dt.replace(tzinfo=_tz.utc)
        return (dt_utc + timedelta(seconds=int(broker_utc_offset_seconds))).replace(tzinfo=None)

    ticks = mt5.copy_ticks_range(resolved, _to_broker_naive(date_from), _to_broker_naive(date_to), flags)
    if ticks is None or len(ticks) == 0:
        return []

    df = pd.DataFrame(ticks)
    if "time" in df.columns:
        utc_series = pd.Series(pd.to_datetime(df["time"] - int(broker_utc_offset_seconds), unit="s", utc=True))
        df["time"] = utc_series.dt.strftime("%Y-%m-%d %H:%M:%S")
    return df.to_dict(orient="records")


def _calculate_dom_vwap(symbol: str, direction: str, volume: float) -> dict[str, Any]:
    """
    Computes Level 2 DOM ladder walk VWAP for large orders using MT5 market depth.
    Walks bids (for sell) or asks (for buy) to compute weighted average execution price
    and expected slippage vs Top-of-Book BBO.
    """
    import MetaTrader5 as _mt5

    mt5: Any = _mt5

    book = mt5.market_book_get(symbol)
    if not book or len(book) == 0:
        return {"has_dom": False, "vwap": None, "slippage_pts": 0.0, "filled_pct": 1.0}

    is_buy = str(direction).lower().strip() == "buy"
    ladder = []
    for item in book:
        item_type = getattr(item, "type", None)
        if item_type is None and isinstance(item, (tuple, list)):
            item_type = item[0]
            item_price = float(item[1])
            item_vol = float(item[2])
        else:
            item_price = float(getattr(item, "price", 0.0))
            item_vol = float(getattr(item, "volume_dbl", getattr(item, "volume", 0.0)))

        if is_buy and item_type == 1:  # BOOK_TYPE_SELL = 1 (Asks walked for BUY)
            ladder.append((item_price, item_vol))
        elif not is_buy and item_type == 2:  # BOOK_TYPE_BUY = 2 (Bids walked for SELL)
            ladder.append((item_price, item_vol))

    if not ladder:
        return {"has_dom": False, "vwap": None, "slippage_pts": 0.0, "filled_pct": 1.0}

    ladder.sort(key=lambda x: x[0], reverse=not is_buy)
    bbo_price = ladder[0][0]

    remaining = float(volume)
    weighted_sum = 0.0
    filled_vol = 0.0

    for p, d in ladder:
        take = min(remaining, d)
        weighted_sum += take * p
        filled_vol += take
        remaining -= take
        if remaining <= 1e-6:
            break

    if filled_vol <= 0:
        return {"has_dom": True, "vwap": bbo_price, "slippage_pts": 0.0, "filled_pct": 0.0}

    vwap = weighted_sum / filled_vol
    info = mt5.symbol_info(symbol)
    point = float(getattr(info, "point", 0.00001) or 0.00001)
    digits = int(getattr(info, "digits", 5) or 5)
    slippage_pts = abs(vwap - bbo_price) / point

    return {
        "has_dom": True,
        "vwap": round(vwap, digits),
        "bbo_price": bbo_price,
        "slippage_pts": round(slippage_pts, 1),
        "filled_pct": round(filled_vol / volume, 2),
    }


MT5_RETCODE_DESCRIPTIONS: dict[int, str] = {
    10004: "Requote: Harga berubah cepat, ulangi order.",
    10006: "Order ditolak oleh broker/server.",
    10007: "Order dibatalkan oleh trader atau sistem.",
    10008: "Order ditempatkan (pending).",
    10009: "Order berhasil dieksekusi.",
    10011: "Error umum pemrosesan order oleh server broker.",
    10012: "Request timeout. Periksa latensi atau koneksi ke broker.",
    10013: "Request tidak valid. Periksa parameter order.",
    10014: "Volume/lot tidak valid (cek min/max/step lot simbol pada broker).",
    10015: "Harga order tidak valid (cek kuotasi harga terkini).",
    10016: "SL/TP tidak valid (jarak terlalu dekat dengan pasar / melanggar stop level broker).",
    10017: "Trading dinonaktifkan untuk simbol ini oleh broker.",
    10018: "Pasar sedang tutup untuk simbol ini.",
    10019: "Margin tidak mencukupi untuk membuka posisi (cek free margin & lot size).",
    10020: "Harga telah berubah (slippage melebihi deviation yang diizinkan).",
    10021: "Tidak ada kuotasi harga untuk memproses order.",
    10022: "Waktu kadaluarsa order pending tidak valid.",
    10023: "Status order telah berubah sebelum diproses.",
    10024: "Terlalu banyak request ke broker dalam waktu singkat (rate limited).",
    10025: "Tidak ada perubahan pada order/posisi yang diminta.",
    10026: "Auto-trading dinonaktifkan oleh server broker.",
    10027: "Algo Trading dinonaktifkan di terminal MT5 (aktifkan tombol Algo Trading di MT5).",
    10028: "Request diblokir karena operasi lain sedang diproses.",
    10029: "Order atau posisi dalam status beku (frozen).",
    10030: "Tipe pengisian (filling mode) tidak didukung untuk simbol ini.",
    10031: "Tidak ada koneksi ke server trading MT5.",
    10032: "Operasi hanya diperbolehkan untuk akun live/real.",
    10033: "Batas jumlah pending order pada broker telah tercapai.",
    10034: "Batas volume maksimum posisi untuk simbol ini telah tercapai.",
    10035: "Posisi sudah ditutup sebelumnya.",
}


def format_mt5_error(retcode: int, comment: str = "") -> str:
    """Format MT5 error retcode into human-actionable Indonesian explanation."""
    desc = MT5_RETCODE_DESCRIPTIONS.get(retcode, "Error broker tidak diketahui.")
    cmt_str = f" [{comment}]" if comment else ""
    return f"retcode={retcode}{cmt_str}: {desc}"


def _capture_chart_screenshot(symbol: str, tf: int, width: int, height: int, filepath: str) -> dict[str, Any]:
    import MetaTrader5 as _mt5

    mt5: Any = _mt5

    charts_fn = getattr(mt5, "charts_get", None)
    screenshot_fn = getattr(mt5, "chart_screenshot", None)
    open_fn = getattr(mt5, "chart_open", None)

    if not callable(screenshot_fn):
        return {
            "success": False,
            "error": "MT5 Python API does not provide GUI chart_screenshot. Use plot_price_chart or get_chart.",
        }

    raw_charts = charts_fn() if callable(charts_fn) else None
    charts = raw_charts if isinstance(raw_charts, (list, tuple)) else []
    target_chart_id = None
    for c in charts:
        if getattr(c, "symbol", "") == symbol:
            target_chart_id = getattr(c, "chart_id", None) or getattr(c, "id", None)
            break

    if target_chart_id is None and callable(open_fn):
        target_chart_id = open_fn(symbol, tf)

    if target_chart_id is None:
        return {"success": False, "error": f"Could not find or open MT5 chart for {symbol}"}

    success = screenshot_fn(target_chart_id, filepath, width, height)
    if success:
        return {"success": True, "chart_id": target_chart_id, "symbol": symbol, "filepath": filepath}
    return {"success": False, "error": f"chart_screenshot returned False for chart_id {target_chart_id}"}
