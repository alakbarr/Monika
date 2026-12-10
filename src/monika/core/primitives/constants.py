# Exit reasons yang dianggap sebagai "market outcome" (bukan admin action)
MARKET_OUTCOME_EXIT_REASONS = [
    "sl_hit",
    "tp_hit",
    "trailing_sl",
    "breakeven_sl",
    "breakeven",
    "partial_tp",
    "equity_sma5_d1",
    "equity_sma5_d1_close_exit",
    "equity_sma5_d1_max_hold",
    "equity_intraday_eod",
    "equity_profit_lock",
    "max_hold_trading_days",
    "metals_m15_be65_max_hold",
    "metals_m15_be65_friday_close",
    "metals_h4_ema20_trail",
    "metals_h4_ema20_max_hold",
    "edge_max_hold",
    "friday_close",
]

# Exit reasons yang tidak dihitung dalam win rate
NON_MARKET_EXIT_REASONS = ["expired_limit", "max_holding_time", "rejected_by_admin"]

# Magic number untuk MT5 orders dari AI Trading Agent
AI_MAGIC_NUMBER = 20250101
CLAUDE_MAGIC_NUMBER = AI_MAGIC_NUMBER  # Backward-compatible alias

# Default timeframes untuk analysis
ANALYSIS_TIMEFRAMES = ["H1", "H4", "D1"]

H4_DATA_MAX_AGE_HOURS = 8.0
D1_DATA_MAX_AGE_HOURS = 32.0

COMPOSITE_BUNDLE_TOOLS: frozenset[str] = frozenset(
    {
        "get_macro_rates",
        "get_macro_sentiment",
        "get_macro_events",
        "get_crypto_context",
        "get_portfolio_state",
        "get_market_context",
        "get_technical_analysis",
        "get_price_data",
        "get_institutional_data",
    }
)

FUNDAMENTAL_SUBMISSION_TOOLS: frozenset[str] = frozenset(
    {
        "submit_fundamental_brief",
        "submit_fundamental",
        "submit_fundamental_analysis",
        "submit_fundamental_brief_schema",
    }
)

ASSET_SUBMISSION_TOOLS: frozenset[str] = frozenset(
    {
        "submit_asset_analysis",
        "submit_asset",
        "submit_trade_analysis",
        "submit_asset_analysis_schema",
    }
)

TERMINAL_SUBMISSION_TOOLS: frozenset[str] = FUNDAMENTAL_SUBMISSION_TOOLS | ASSET_SUBMISSION_TOOLS
