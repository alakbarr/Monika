# ==============================================================================
# File: backtest/engines/crypto_engine.py
# Monika Institutional Crypto Derivatives Simulation Engine
# ==============================================================================

"""
Crypto Spot & Perpetual Derivatives Simulation Engine:
  1. 24/7 continuous calendar trading without weekend market closures.
  2. Maker / Taker fee schedule modeling (default: 2 bps maker, 5 bps taker).
  3. 8-hour perpetual funding rate cashflow settlement (00:00, 08:00, 16:00 UTC).
  4. Dynamic maintenance margin and liquidation threshold calculation.
"""

from monika.domain.execution.market_friction import CryptoFriction as CryptoEngine
from monika.domain.execution.market_friction import CryptoMarketRules

__all__ = ["CryptoEngine", "CryptoMarketRules"]
