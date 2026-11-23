# ==============================================================================
# File: interfaces/cli/tui_app/constants.py
# Description: Constants and defaults for Monika TUI Terminal Dashboard
# ==============================================================================

import os
from typing import List, Tuple

from monika.core.config.risk_defaults import (
    DEFAULT_MAX_DAILY_DRAWDOWN_PERCENT,
    DEFAULT_MAX_WEEKLY_DRAWDOWN_PERCENT,
)

DEFAULT_API_URL: str = (
    os.environ.get("MONIKA_API_URL")
    or os.environ.get("TRADEAGENT_API_URL")
    or os.environ.get("DASHBOARD_URL")
    or "http://127.0.0.1:8000"
)

COMMAND_SUGGESTIONS: List[str] = [
    "status",
    "pause",
    "resume",
    "kill",
    "chat",
    "refresh",
    "config",
    "theme",
    "steer",
    "queue",
    "dequeue",
    "sessions",
    "logs",
    "clear",
    "help",
    "quit",
]

DETERMINISTIC_RISK_CHECKS: List[Tuple[str, str, str, str]] = [
    ("Daily Trade Count", "--", "≤ 10 / day", "UNVERIFIED"),
    ("Trading Not Paused", "--", "Emergency Pause = False", "UNVERIFIED"),
    ("Edge Status Not Paused", "--", "Min WR 50%, Exp > 0", "UNVERIFIED"),
    ("VIX Volatility Threshold", "--", "≤ 32.0 (Extreme Volatility)", "UNVERIFIED"),
    ("Flash Crash Cooldown", "--", "15m Post-Spike Lockout", "UNVERIFIED"),
    ("Sizing Valid", "--", "Non-Zero Valid Lots", "UNVERIFIED"),
    ("Lot Size Limit", "--", "Account Tier Capped", "UNVERIFIED"),
    ("Daily Drawdown", "--", f"≤ {DEFAULT_MAX_DAILY_DRAWDOWN_PERCENT:.1f}% Max Daily Loss", "UNVERIFIED"),
    ("Weekly Drawdown", "--", f"≤ {DEFAULT_MAX_WEEKLY_DRAWDOWN_PERCENT:.1f}% Max Weekly Loss", "UNVERIFIED"),
    ("Max Concurrent Positions", "--", "≤ 5 Simultaneous Positions", "UNVERIFIED"),
    ("No Duplicate Symbol", "--", "1 Position / Pair Max", "UNVERIFIED"),
    ("Portfolio Heat", "--", "≤ 6.0% Total Equity at Risk", "UNVERIFIED"),
    ("Weekend Proximity", "--", "Friday 20:00 UTC Close Gate", "UNVERIFIED"),
    ("Rollover Window", "--", "21:55-22:15 UTC Spread Lock", "UNVERIFIED"),
    ("Post-SL Cooldown", "--", "30m Loss Quarantine", "UNVERIFIED"),
    ("News Window Filter", "--", "±15m High-Impact Red Folder", "UNVERIFIED"),
    ("Correlation Exposure", "--", "Max 0.70 Pair Correlation", "UNVERIFIED"),
    ("Consecutive Losses", "--", "Max 3 Streak Loss Limit", "UNVERIFIED"),
    ("Data Freshness", "--", "≤ 60s Quote Latency", "UNVERIFIED"),
    ("TimesFM Expectancy", "--", "Directional Forecast ≥ 0", "UNVERIFIED"),
    ("Schmitt Regime Filter", "--", "Valid Market State", "UNVERIFIED"),
    ("VPIN Toxicity Filter", "--", "≤ 0.55 Toxic Order Flow", "UNVERIFIED"),
]
