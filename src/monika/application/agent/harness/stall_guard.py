import hashlib
import json
import logging
from collections import deque
from typing import Any, Optional, Set, Tuple

logger = logging.getLogger("TradingAgent.Harness.StallGuard")

# Set of tools considered read-only / idempotent
READ_ONLY_TOOLS: Set[str] = {
    "get_price_history",
    "get_technical_indicators",
    "get_atr",
    "get_swing_points",
    "get_structure_breaks",
    "get_smc_zones",
    "get_fibonacci_levels",
    "get_optimal_intraday_levels",
    "get_daily_range_context",
    "get_news_items",
    "get_news_digest",
    "get_retail_sentiment",
    "get_funding_rate",
    "get_fear_greed_index",
    "get_forex_sentiment",
    "get_fxssi_sentiment",
    "get_structured_sentiment",
    "get_dxy",
    "get_vix",
    "get_fedwatch_probabilities",
    "get_yield_data",
    "get_cot_report",
    "get_economic_calendar",
    "get_account_info",
    "get_open_positions",
    "get_trade_history",
    "get_active_triggers",
    "get_system_health",
    "get_paper_trading_performance",
    "get_verified_market_snapshot",
    "get_comprehensive_asset_brief",
    "get_market_quote",
    "get_ohlcv",
    "get_rate",
    "get_tick",
    "get_candles",
    "search_tools",
    "describe_tool",
    "calculate_position_size",
    "calculate_optimal_sizing",
    "calculate_correlation",
    "calculate_risk_metrics",
    "calculate_atr",
    "estimate_slippage",
    "check_risk_gate",
    "inspect_code",
    "list_tools",
    "ping",
}

STATE_ADVANCING_TOOLS: Set[str] = {
    "submit_asset_analysis",
    "submit_fundamental_brief",
    "propose_action",
    "place_order",
    "modify_position",
    "close_position",
}

COMPUTATION_EXPERIMENT_TOOLS: frozenset[str] = frozenset(
    {
        "execute_code",
        "execute_analysis_code",
        "run_strategy_backtest",
        "run_custom_strategy_backtest",
        "evaluate_strategy_portfolio",
        "audit_candidate_on_sealed_holdout",
        "run_walk_forward_analysis",
        "run_walk_forward_optimization",
        "run_monte_carlo_simulation",
        "create_or_update_custom_strategy",
        "sync_historical_data_for_backtest",
    }
)

RESEARCH_DISCOVERY_TOOLS: frozenset[str] = frozenset(
    {
        "web_search",
        "read_url",
        "search_academic",
        "web_fetch",
        "fetch_web_page",
        "scrape_url",
    }
)

WORKSPACE_EXPLORATION_TOOLS: frozenset[str] = frozenset(
    {
        "read_file",
        "search_files",
        "search_text",
        "grep",
        "grep_search",
        "find_by_name",
        "glob",
        "list_dir",
        "view_file",
        "lsp_query",
        "session_search",
    }
)


class StallGuard:
    """
    State-Aware Stall Guard (H-8).
    Monitors consecutive read-only tool loops and stalled iterations.
    Injects stall warnings when loop threshold is reached and triggers forced termination
    if agent fails to advance state after warnings.
    """

    def __init__(
        self,
        warning_threshold: int = 10,
        force_terminate_threshold: int = 16,
        novel_research_allowance: int = 8,
        novel_workspace_read_allowance: int = 0,
    ):
        self.warning_threshold = warning_threshold
        self.force_terminate_threshold = force_terminate_threshold
        self.novel_research_allowance = novel_research_allowance
        self.novel_workspace_read_allowance = max(0, int(novel_workspace_read_allowance))
        self.consecutive_read_count = 0
        self.redundant_read_count = 0
        self._novel_research_streak = 0
        self._novel_workspace_read_streak = 0
        self.warning_issued = False
        self.warning_turns_count = 0
        self.seen_content_hashes: deque[str] = deque(maxlen=20)
        self.seen_tool_signatures: deque[str] = deque(maxlen=20)
        self._last_turn_idx: Optional[int] = None

    def is_read_only(self, tool_name: str) -> bool:
        if tool_name in STATE_ADVANCING_TOOLS or tool_name in COMPUTATION_EXPERIMENT_TOOLS:
            return False
        if tool_name in READ_ONLY_TOOLS:
            return True
        return tool_name.startswith(
            (
                "get_",
                "read_",
                "query_",
                "fetch_",
                "search_",
                "load_",
                "calculate_",
                "estimate_",
                "check_",
                "inspect_",
                "list_",
            )
        )

    @staticmethod
    def _build_signature(tool_name: str, tool_args: Any) -> str:
        """Build a normalized tool+args signature for redundancy detection."""
        return f"{tool_name}:{json.dumps(tool_args, sort_keys=True, default=str)}" if tool_args else tool_name

    def _increment_turn_counters(self, turn_idx: Optional[int]) -> None:
        """Advance consecutive read and post-warning counters once per reasoning turn."""
        if turn_idx is not None:
            if turn_idx != self._last_turn_idx:
                self._last_turn_idx = turn_idx
                self.consecutive_read_count += 1
                if self.warning_issued:
                    self.warning_turns_count += 1
        else:
            self.consecutive_read_count += 1
            if self.warning_issued:
                self.warning_turns_count += 1

    def _record_result_hash(self, tool_name: str, tool_result: Any) -> None:
        """Track result hash to catch identical query loops."""
        if tool_result is not None:
            try:
                res_str = f"{tool_name}:{json.dumps(tool_result, sort_keys=True, default=str)}"
                h = hashlib.md5(res_str.encode("utf-8")).hexdigest()
                self.seen_content_hashes.append(h)
            except Exception as exc:
                logger.debug("StallGuard result content digest hashing skipped for %s: %s", tool_name, exc)

    def record_call(
        self,
        tool_name: str,
        tool_result: Any = None,
        turn_idx: Optional[int] = None,
        tool_args: Any = None,
    ) -> None:
        """Record execution of a tool and update stall counters per reasoning turn."""
        if tool_name in COMPUTATION_EXPERIMENT_TOOLS:
            sig = self._build_signature(tool_name, tool_args)
            is_redundant = sig in self.seen_tool_signatures
            self.seen_tool_signatures.append(sig)
            if is_redundant:
                self.redundant_read_count += 1
                self._increment_turn_counters(turn_idx)
            else:
                self.consecutive_read_count = 0
                self.warning_issued = False
                self.warning_turns_count = 0
                if turn_idx is not None:
                    self._last_turn_idx = turn_idx
            self._record_result_hash(tool_name, tool_result)
            return

        if tool_name in RESEARCH_DISCOVERY_TOOLS:
            sig = self._build_signature(tool_name, tool_args)
            is_redundant = sig in self.seen_tool_signatures
            self.seen_tool_signatures.append(sig)
            if is_redundant:
                self.redundant_read_count += 1
                self._increment_turn_counters(turn_idx)
            else:
                self._novel_research_streak += 1
                if self._novel_research_streak <= self.novel_research_allowance:
                    self.consecutive_read_count = 0
                    self.warning_issued = False
                    self.warning_turns_count = 0
                    if turn_idx is not None:
                        self._last_turn_idx = turn_idx
                else:
                    self._increment_turn_counters(turn_idx)
            self._record_result_hash(tool_name, tool_result)
            return

        if self.novel_workspace_read_allowance > 0 and tool_name in WORKSPACE_EXPLORATION_TOOLS:
            sig = self._build_signature(tool_name, tool_args)
            is_redundant = sig in self.seen_tool_signatures
            self.seen_tool_signatures.append(sig)
            if is_redundant:
                self.redundant_read_count += 1
                self._increment_turn_counters(turn_idx)
            else:
                self._novel_workspace_read_streak += 1
                if self._novel_workspace_read_streak <= self.novel_workspace_read_allowance:
                    self.consecutive_read_count = 0
                    self.warning_issued = False
                    self.warning_turns_count = 0
                    if turn_idx is not None:
                        self._last_turn_idx = turn_idx
                else:
                    self._increment_turn_counters(turn_idx)
            self._record_result_hash(tool_name, tool_result)
            return

        if not self.is_read_only(tool_name):
            # Mutating / state-advancing tool breaks the stall
            self.reset()
            return

        sig = self._build_signature(tool_name, tool_args)
        is_redundant = sig in self.seen_tool_signatures
        self.seen_tool_signatures.append(sig)
        if is_redundant:
            self.redundant_read_count += 1

        self._increment_turn_counters(turn_idx)
        self._record_result_hash(tool_name, tool_result)

    def check_stall(self) -> Tuple[bool, bool, Optional[str]]:
        """
        Evaluate current execution state for stall conditions.
        Returns:
            (is_stall_warning, is_force_terminate, message)
        """
        # 1. Check for identical result looping (>= 4 times exact same result)
        content_repeat_count = 0
        if self.seen_content_hashes:
            latest = self.seen_content_hashes[-1]
            content_repeat_count = self.seen_content_hashes.count(latest)

        # 2. Check for force termination condition
        if (
            self.consecutive_read_count >= self.force_terminate_threshold
            or self.redundant_read_count >= 6
            or (self.warning_issued and self.warning_turns_count >= 4)
            or content_repeat_count >= 5
        ):
            msg = (
                f"[STALL GUARD CRITICAL]: Execution stalled across {self.consecutive_read_count} "
                f"consecutive read-only tool calls without state advancement. "
                f"Halting tool execution. You MUST synthesize and output your final conclusion now."
            )
            logger.warning(f"[StallGuard] Force terminate triggered: {msg}")
            return (False, True, msg)

        # 3. Check for warning condition
        if (
            self.consecutive_read_count >= self.warning_threshold
            or self.redundant_read_count >= 3
            or content_repeat_count >= 3
        ):
            self.warning_issued = True
            msg = (
                f"[STALL GUARD WARNING]: You have executed {self.consecutive_read_count} consecutive "
                f"read-only tool calls. Do not make further redundant data requests. "
                f"Synthesize your collected findings and conclude your analysis."
            )
            logger.info(f"[StallGuard] Warning triggered: {msg}")
            return (True, False, msg)

        return (False, False, None)

    def reset(self) -> None:
        """Reset stall counters upon state-advancing actions."""
        self.consecutive_read_count = 0
        self.redundant_read_count = 0
        self._novel_research_streak = 0
        self._novel_workspace_read_streak = 0
        self.warning_issued = False
        self.warning_turns_count = 0
        self.seen_tool_signatures.clear()
        self._last_turn_idx = None
        self.seen_content_hashes.clear()


def resolve_workspace_read_allowance(domain_profile: Optional[str] = None) -> int:
    """Return domain-aware novel workspace exploration read allowance."""
    norm = str(domain_profile or "").strip().lower()
    if norm in ("coding", "devops", "research", "general", "subagent"):
        return 25
    return 8


__all__ = [
    "COMPUTATION_EXPERIMENT_TOOLS",
    "READ_ONLY_TOOLS",
    "RESEARCH_DISCOVERY_TOOLS",
    "STATE_ADVANCING_TOOLS",
    "WORKSPACE_EXPLORATION_TOOLS",
    "StallGuard",
    "resolve_workspace_read_allowance",
]
