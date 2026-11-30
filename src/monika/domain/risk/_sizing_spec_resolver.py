"""Instrument specification resolvers (dynamic MT5/DB and synchronous broker/SSOT)."""

from __future__ import annotations

import asyncio
import dataclasses
from datetime import datetime
import inspect
import logging
import math
from typing import Any

from monika.domain.market.instrument_identity import is_equity_cfd_symbol, strip_broker_affixes
from monika.domain.risk.instruments.instruments import (
    DEFAULT_INSTRUMENTS,
    InstrumentSpec,
    _resolve_broker_pip_size,
    get_instrument_spec,
    make_equity_cfd_spec,
    parse_broker_symbol_info,
)

logger = logging.getLogger("monika.domain.risk.position_sizing")


async def resolve_instrument_spec_dynamic(
    mt5_client: Any,
    session: Any,
    symbol: str,
    as_of: datetime | None = None,
    *,
    require_live_spec: bool = False,
) -> InstrumentSpec | None:
    """Resolve instrument spec dynamically from live MT5 or DB-adjusted defaults."""
    get_sym_info_fn = getattr(mt5_client, "get_symbol_info", None) if mt5_client is not None else None
    if callable(get_sym_info_fn):
        try:
            raw_res = get_sym_info_fn(symbol)
            if inspect.isawaitable(raw_res):
                async with asyncio.timeout(5.0):
                    info = await raw_res
            else:
                info = None
            if info is not None:
                digits = int(info.get("digits", 5))
                point = float(info.get("point", 0.00001))
                pip_size = _resolve_broker_pip_size(symbol, digits, point)
                stops_pts = float(info.get("stops_level", 0) or 0)
                stops_pips = (stops_pts * point) / pip_size if stops_pts > 0 and pip_size > 0 else 0.0
                is_eq = is_equity_cfd_symbol(symbol)
                tick_size = float(info.get("tick_size") or info.get("trade_tick_size") or 0.00001) or 0.00001
                contract_size = float(
                    info.get("contract_size") or info.get("trade_contract_size") or (100.0 if is_eq else 100000.0)
                )
                raw_tv = info.get("tick_value") if info.get("tick_value") is not None else info.get("trade_tick_value")
                if raw_tv is None:
                    if require_live_spec and not is_eq:
                        logger.warning(f"Live broker omitted tick_value for {symbol} (fail-closed)")
                        return None
                    tick_value = contract_size * tick_size if is_eq else 1.0
                else:
                    tick_value = float(raw_tv)
                    if not math.isfinite(tick_value) or tick_value <= 0.0:
                        if is_eq:
                            tick_value = contract_size * tick_size
                        else:
                            logger.warning(
                                f"Invalid broker tick_value={raw_tv!r} for {symbol}; rejecting spec (fail-closed)"
                            )
                            return None
                if not all(
                    math.isfinite(v) and v > 0.0 for v in (point, pip_size, tick_size, tick_value, contract_size)
                ):
                    logger.warning(f"Non-finite or non-positive broker spec fields for {symbol} (fail-closed)")
                    return None
                pip_val = tick_value * (1.0 / tick_size) * pip_size
                vmin = float(info.get("volume_min", 0.01) or 0.01)
                vmax = float(info.get("volume_max", 500.0 if is_eq else 100.0) or 100.0)
                vstep = float(info.get("volume_step", 0.01) or 0.01)
                spec = InstrumentSpec(symbol, pip_size, pip_val, contract_size, vmin, vmax, vstep, digits, stops_pips)
                spec._source = "mt5_live"
                return spec
            if require_live_spec:
                logger.warning(f"Live broker returned no symbol info for {symbol} (fail-closed)")
                return None
        except Exception as e:
            logger.warning(f"MT5 symbol info fetch failed for {symbol} (fail-closed): {e}")
            return None

    if is_equity_cfd_symbol(symbol):
        return make_equity_cfd_spec(symbol)

    clean_affix = strip_broker_affixes(symbol)
    if symbol in DEFAULT_INSTRUMENTS or clean_affix in DEFAULT_INSTRUMENTS:
        key = symbol if symbol in DEFAULT_INSTRUMENTS else clean_affix
        spec = dataclasses.replace(DEFAULT_INSTRUMENTS[key], symbol=symbol)
        if symbol in ("USDJPY", "USDCAD", "USDCHF"):
            try:
                from monika.domain.ports import get_default_risk_data_provider

                repo = get_default_risk_data_provider(session=session)
                if repo is not None:
                    bars = await repo.get_recent_price_bars(
                        symbol=symbol, timeframe="H4", limit=1, as_of=as_of, session=session
                    )
                    if bars and bars[-1].get("close", 0) > 0:
                        dynamic_pip_value = (spec.contract_size * spec.pip_size) / float(bars[-1]["close"])
                        spec = dataclasses.replace(spec, pip_value_usd=round(dynamic_pip_value, 4))
            except Exception as dyn_err:
                logger.debug(f"[{symbol}] Failed to dynamically update pip value from DB: {dyn_err}")
        spec._source = "default"
        return spec

    fallback_spec = get_instrument_spec(symbol, mt5_client=mt5_client)
    if fallback_spec:
        return fallback_spec
    logger.error(f"Unknown symbol {symbol} — no MT5 or default instrument specification available.")
    return None


def resolve_instrument_spec_sync(mt5_client: Any, symbol: str) -> InstrumentSpec | None:
    """Resolve instrument specification synchronously from broker client or default SSOT."""
    if mt5_client is not None:
        try:
            info: Any = None
            if hasattr(mt5_client, "symbol_info") and callable(mt5_client.symbol_info):
                info = mt5_client.symbol_info(symbol)
            elif hasattr(mt5_client, "get_symbol_info_sync") and callable(mt5_client.get_symbol_info_sync):
                info = mt5_client.get_symbol_info_sync(symbol)
            elif hasattr(mt5_client, "get_instrument_spec") and callable(mt5_client.get_instrument_spec):
                info = mt5_client.get_instrument_spec(symbol)
            parsed = parse_broker_symbol_info(symbol, info)
            if parsed is not None:
                return parsed
        except Exception as e:
            logger.debug(f"Broker symbol info unavailable for {symbol}: {e}")

    spec = get_instrument_spec(symbol, mt5_client=None)
    if spec is not None:
        spec._source = "default"
        return spec
    logger.error(f"Unknown symbol {symbol} — no MT5 or default instrument specification available.")
    return None
