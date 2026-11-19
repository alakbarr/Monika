# ==============================================================================
# File: indicators/structure.py
# ==============================================================================

"""
Market Structure Pure Domain Calculator (Facade).
Modular implementations live in `monika.domain.indicators.smc.*`.
"""

from __future__ import annotations

from monika.domain.indicators.smc.fvg import check_fvg_filled, find_fvg
from monika.domain.indicators.smc.models import (
    FVG_MAX_DISTANCE,
    FVGData,
    LiquidityZoneData,
    OrderBlockData,
    StructureBreakData,
    _search_ts,
    get_fvg_max_distance,
)
from monika.domain.indicators.smc.order_blocks import find_order_blocks
from monika.domain.indicators.smc.structure_breaks import (
    MarketStructureAnalyzer,
    MarketStructureCalculator,
    detect_structure_breaks,
    find_liquidity_zones,
)
from monika.domain.indicators.smc.swings import find_sr_zones, find_swings

__all__ = [
    "FVG_MAX_DISTANCE",
    "FVGData",
    "LiquidityZoneData",
    "MarketStructureAnalyzer",
    "MarketStructureCalculator",
    "OrderBlockData",
    "StructureBreakData",
    "_search_ts",
    "check_fvg_filled",
    "detect_structure_breaks",
    "find_fvg",
    "find_liquidity_zones",
    "find_order_blocks",
    "find_sr_zones",
    "find_swings",
    "get_fvg_max_distance",
]
