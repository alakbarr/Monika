import logging
import math
from datetime import datetime, timedelta, UTC
from typing import Optional
from zoneinfo import ZoneInfo

logger = logging.getLogger(__name__)

_NY_TZ = ZoneInfo("America/New_York")

FALLBACK_SWAP = {
    "EURUSD": {"long": -6.5, "short": 1.2},
    "GBPUSD": {"long": -4.8, "short": -0.5},
    "USDJPY": {"long": 3.1, "short": -8.2},
    "EURJPY": {"long": 2.0, "short": -7.5},
    "GBPJPY": {"long": 3.5, "short": -9.0},
    "AUDJPY": {"long": 2.5, "short": -7.5},
    "CADJPY": {"long": 2.5, "short": -7.5},
    "NZDJPY": {"long": 2.8, "short": -8.0},
    "CHFJPY": {"long": 0.5, "short": -4.5},
    "AUDUSD": {"long": -2.0, "short": -1.0},
    "XAUUSD": {"long": -8.0, "short": -3.0},
    "XAGUSD": {"long": -4.0, "short": -2.0},
    "US500": {"long": -3.5, "short": -1.5},
    "US100": {"long": -1.17, "short": -0.25},  # Verified FBS-Demo: -117.2/-25.3 pt * $0.10 / 10 (cs=1 fallback)
    "USTEC": {"long": -1.17, "short": -0.25},
    "US30": {"long": -5.34, "short": -2.37},  # Verified FBS-Demo: -534.15/-237.2 pt * $0.10 / 10 (cs=1 fallback)
    "BTCUSD": {"long": -15.0, "short": -15.0},
    "ETHUSD": {"long": -4.23, "short": -2.11},  # Verified FBS-Demo: -42.25/-21.13 pt * $0.10 (cs=10)
    "SOLUSD": {"long": -0.20, "short": -0.18},  # Verified FBS-Demo: -20/-18 pt * $0.10 / 10 (cs=1 fallback)
    "XTIUSD": {"long": -5.0, "short": -2.0},
    "XBRUSD": {"long": -5.0, "short": -2.0},
}


def _count_ny_rollovers(start_time: datetime, holding_hours: float) -> float:
    """Count FX 17:00 America/New_York rollover boundaries crossed (Wednesday = 3x swap)."""
    start_utc = start_time.replace(tzinfo=UTC) if start_time.tzinfo is None else start_time.astimezone(UTC)
    end_utc = start_utc + timedelta(hours=holding_hours)

    start_ny = start_utc.astimezone(_NY_TZ)
    first_roll_ny = start_ny.replace(hour=17, minute=0, second=0, microsecond=0)
    if first_roll_ny <= start_ny:
        first_roll_ny += timedelta(days=1)

    effective_nights = 0.0
    cur_roll_ny = first_roll_ny
    while cur_roll_ny.astimezone(UTC) <= end_utc:
        # Wednesday rollover (weekday == 2) incurs 3x swap
        multiplier = 3.0 if cur_roll_ny.weekday() == 2 else 1.0
        effective_nights += multiplier
        cur_roll_ny = (cur_roll_ny + timedelta(days=1)).replace(hour=17, minute=0, second=0, microsecond=0)
    return effective_nights


async def estimate_swap_cost(
    symbol: str,
    direction: str,
    lots: float,
    holding_hours: float,
    start_time: Optional[datetime] = None,
    mt5_client=None,
    entry_price: Optional[float] = None,
    contract_size: Optional[float] = None,
) -> float:
    """Estimate overnight swap cost across NY 17:00 rollover boundaries, honoring swap_mode=0 (disabled)."""
    if not math.isfinite(lots) or lots <= 0 or not math.isfinite(holding_hours) or holding_hours <= 0:
        return 0.0
    if holding_hours < 24.0 and not start_time:
        return 0.0

    if start_time is not None:
        effective_nights = _count_ny_rollovers(start_time, holding_hours)
    else:
        effective_nights = float(max(0, int(holding_hours // 24)))

    if effective_nights == 0.0:
        return 0.0

    per_night: Optional[float] = None
    dir_clean = (direction or "").strip().lower()
    is_buy = dir_clean in ("buy", "long")

    from monika.domain.market.instrument_identity import is_equity_cfd_symbol

    if mt5_client:
        try:
            info = await mt5_client.get_symbol_info(symbol)
            if info:
                raw_mode = info.get("swap_mode")
                swap_mode = 1 if raw_mode is None else int(raw_mode)
                if swap_mode == 0:
                    return 0.0

                raw_swap = info.get("swap_long") if is_buy else info.get("swap_short")
                point = info.get("point")
                tick_value = info.get("tick_value") or info.get("trade_tick_value")
                tick_size = info.get("tick_size") or info.get("trade_tick_size")

                if raw_swap is not None and math.isfinite(float(raw_swap)):
                    if swap_mode == 1:  # in points
                        if (
                            point is not None
                            and tick_value is not None
                            and tick_size is not None
                            and float(tick_size) > 0
                        ):
                            point_val = float(tick_value) / float(tick_size) * float(point)
                        else:
                            point_val = 0.1
                        per_night = float(raw_swap) * point_val
                    elif swap_mode in (5, 6):  # annualized % interest
                        cs = float(
                            contract_size
                            or info.get("contract_size")
                            or info.get("trade_contract_size")
                            or (100.0 if is_equity_cfd_symbol(symbol) else 100_000.0)
                        )
                        px = float(entry_price or info.get("ask") or info.get("bid") or 0.0)
                        if px > 0.0 and cs > 0.0:
                            per_night = ((cs * px) * (float(raw_swap) / 100.0)) / 360.0
                    else:
                        per_night = float(raw_swap)
        except Exception as e:
            logger.warning(f"Failed to fetch live swap for {symbol}: {e}")

    if per_night is None:
        if is_equity_cfd_symbol(symbol):
            px = float(entry_price or 100.0)
            cs = float(contract_size or 100.0)
            ann_rate = -0.0685 if is_buy else -0.035
            per_night = (cs * px * ann_rate) / 360.0
        else:
            per_night = FALLBACK_SWAP.get(symbol, {}).get("long" if is_buy else "short", -3.0)

    return round(float(per_night) * lots * effective_nights, 2)
