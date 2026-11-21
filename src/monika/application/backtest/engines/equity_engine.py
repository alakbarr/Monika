# ==============================================================================
# File: backtest/engines/equity_engine.py
# Monika Institutional Equity Settlement & Exchange Simulation Engine
# ==============================================================================

"""
Cash Equity Simulation Engine:
  1. T+1 settlement rules (positions purchased today cannot be liquidated before next calendar trading day).
  2. 100-share round-lot quantization.
  3. Short-selling borrow fee deduction (borrow cost drag for short legs).
  4. Regulatory transaction fees (SEC Section 31 + FINRA TAF modeling).
"""

from monika.domain.execution.market_friction import EquityFriction as EquityEngine
from monika.domain.execution.market_friction import EquityMarketRules

__all__ = ["EquityEngine", "EquityMarketRules"]
