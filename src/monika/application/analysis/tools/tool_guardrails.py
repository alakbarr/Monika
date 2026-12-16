# ==============================================================================
# File: analysis/tools/tool_guardrails.py
# ==============================================================================

"""
Unified Tool Guardrail Controller.

Consolidates tool execution safety guardrails into an independent controller layer
shared between the autonomous AgentHarness and interactive ChatAgent.

Key Protections:
1. ToolCallSignature: Deterministic hashing of tool_name + sorted_args to detect and suppress infinite loop repetitions (>2-3 identical calls).
2. MonotonicRiskGuard: Prohibits downstream execution if the cycle has already registered a risk denial or kill-switch activation.
3. ReadBeforeActGuard: Mandates that market/technical data must be retrieved prior to generating trade submissions.
4. MandatorySizingGuard: Verifies position sizing and lot parameters prior to order dispatch.
5. CategoryTurnCapGuard: Enforces per-category call quotas (macro, news, sentiment, technical, execution).
"""

from collections import deque
from dataclasses import dataclass
import hashlib
import json
import logging
from typing import Any, Dict, List, Optional, Set

from monika.application.analysis.tools._guardrail_evaluators import (
    CategoryTurnCapGuard,
    DenialCircuitBreakerGuard,
    PlanModeGuard,
    ReadBeforeMutateGuard,
    TransientToolErrorBudget,
    record_controller_tool_call,
    validate_controller_tool_call,
)

logger = logging.getLogger("TradingAgent.ToolGuardrails")


# Category mapping for tools
DATA_READ_TOOLS: Set[str] = {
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
    "get_stablecoin_liquidity",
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
    "get_trade_details",
    "get_broker_expenses_summary",
    "get_mt5_deal_history",
    "get_mt5_order_history",
    "get_mt5_broker_logs",
    "get_mt5_terminal_info",
    "get_active_triggers",
    "get_system_health",
    "get_recent_system_messages",
    "list_operator_commands",
    "get_paper_trading_performance",
    "get_verified_market_snapshot",
    "get_comprehensive_asset_brief",
    "get_market_quote",
    "get_ohlcv",
    "get_rate",
    "get_tick",
    "get_candles",
    "inspect_database_schema",
    "read_database_records",
    "get_macro_rates",
    "get_macro_sentiment",
    "get_macro_events",
    "get_crypto_context",
    "get_portfolio_state",
    "get_market_context",
    "get_price_data",
    "get_institutional_data",
    "get_technical_analysis",
}

DATABASE_IMMUTABLE_TABLES: Set[str] = {
    "activity_log",
    "token_usage_log",
    "order_events",
    "trading_events",
    "telegram_conversations",
    "orders_log",
    "risk_states",
    "system_state",
    "circuit_breakers",
    "paper_trades",
    "closed_trades",
    "positions",
}

TERMINAL_ACTION_TOOLS: Set[str] = {
    "submit_asset_analysis",
    "submit_fundamental_brief",
}

TOOL_CATEGORIES: Dict[str, List[str]] = {
    "macro": [
        "get_dxy",
        "get_vix",
        "get_fedwatch_probabilities",
        "get_yield_data",
        "get_cot_report",
        "get_economic_calendar",
        "get_macro_rates",
        "get_macro_sentiment",
        "get_macro_events",
        "get_crypto_context",
    ],
    "news": [
        "get_news_items",
        "get_news_digest",
        "search_financial_news",
    ],
    "sentiment": [
        "get_retail_sentiment",
        "get_funding_rate",
        "get_stablecoin_liquidity",
        "get_fear_greed_index",
        "get_forex_sentiment",
        "get_fxssi_sentiment",
        "get_structured_sentiment",
    ],
    "technical": [
        "get_price_history",
        "get_technical_indicators",
        "get_atr",
        "get_swing_points",
        "get_structure_breaks",
        "get_smc_zones",
        "get_fibonacci_levels",
        "get_optimal_intraday_levels",
        "get_daily_range_context",
        "get_verified_market_snapshot",
        "get_comprehensive_asset_brief",
        "get_market_quote",
        "get_chart",
    ],
    "order": [
        "submit_asset_analysis",
        "place_order",
        "propose_action",
        "modify_position",
        "close_position",
    ],
    "database": [
        "inspect_database_schema",
        "read_database_records",
    ],
}


@dataclass(frozen=True)
class GuardrailVerdict:
    """Hasil evaluasi guardrail terhadap sebuah panggilan tool."""

    allowed: bool
    guard_name: str
    reason: str
    action: str = "allow"  # 'allow', 'suppress', 'reject', 'nudge'
    suggested_fix: Optional[str] = None
    modified_args: Optional[Dict[str, Any]] = None

    def __bool__(self) -> bool:
        return self.allowed


class ToolCallSignature:
    """Helper untuk hashing deterministik nama dan argumen tool."""

    @staticmethod
    def compute(tool_name: str, tool_input: Any) -> str:
        try:
            if isinstance(tool_input, dict):
                sig_args = json.dumps(tool_input, sort_keys=True, default=str)
            else:
                sig_args = str(tool_input)
        except Exception:
            sig_args = str(tool_input)

        md5_hash = hashlib.md5(sig_args.encode("utf-8")).hexdigest()
        return f"{tool_name}:{md5_hash}"


class BatchCycleGuard:
    """Mendeteksi perulangan siklus pemanggilan tool multi-langkah (periode 2 s/d 4: A->B->A->B)."""

    def __init__(self, max_period: int = 4, history_len: int = 32):
        self.max_period = max_period
        self._history: deque[str] = deque(maxlen=history_len)

    def record(self, sig: str) -> None:
        self._history.append(sig)

    def detect_cycle(self) -> Optional[tuple[int, int]]:
        """Mengembalikan (period, laps) jika siklus berulang >= 2 lap penuh (3x putaran)."""
        n = len(self._history)
        for period in range(2, self.max_period + 1):
            if n < period * 3:
                continue
            laps = 1
            while True:
                base = n - period * (laps + 1)
                if base < 0:
                    break
                is_equal = all(self._history[base + i] == self._history[n - period + i] for i in range(period))
                if not is_equal:
                    break
                laps += 1
            if laps >= 3:
                return period, laps
        return None

    def reset(self) -> None:
        self._history.clear()


class AntiOscillationGuard:
    """Mendeteksi dan menekan perulangan panggilan tool identik serta siklus multi-tool bergantian."""

    def __init__(self, window_size: int = 10, threshold: int = 2):
        self.window_size = window_size
        self.threshold = threshold
        self._history: deque[str] = deque(maxlen=window_size)
        self._counts: Dict[str, int] = {}
        self._last_sig: Optional[str] = None
        self._consecutive_count: int = 0
        self._batch_cycle_guard = BatchCycleGuard(max_period=4, history_len=32)

    def evaluate(self, sig: str, tool_name: str) -> GuardrailVerdict:
        from monika.core.primitives.constants import TERMINAL_SUBMISSION_TOOLS

        cycle = self._batch_cycle_guard.detect_cycle()
        if cycle and tool_name not in TERMINAL_SUBMISSION_TOOLS:
            period, laps = cycle
            return GuardrailVerdict(
                allowed=False,
                guard_name="AntiOscillationGuard",
                reason=(
                    f"Multi-step batch cycle loop detected (period={period}, repeated {laps} laps). "
                    f"Agent is alternating between tools without advancing analysis. "
                    f"Do not cycle calls. Conclude analysis immediately."
                ),
                action="suppress",
                suggested_fix="Synthesize existing observation and conclude analysis.",
            )

        if sig == self._last_sig:
            self._consecutive_count += 1
        else:
            self._last_sig = sig
            self._consecutive_count = 1

        recent_count = self._history.count(sig)
        total_count = self._counts.get(sig, 0) + 1

        threshold = getattr(self, "threshold", 2)
        if tool_name in ("calculate_position_size", "calculate_size", "get_optimal_intraday_levels"):
            threshold = max(threshold, 5)
        elif tool_name in TERMINAL_SUBMISSION_TOOLS:
            threshold = max(threshold, 4)

        if self._consecutive_count >= threshold or recent_count >= threshold or total_count >= (threshold + 1):
            return GuardrailVerdict(
                allowed=False,
                guard_name="AntiOscillationGuard",
                reason=(
                    f"Tool '{tool_name}' with identical parameters was already executed "
                    f"(consecutive={self._consecutive_count}, recent={recent_count}, total={total_count}). "
                    f"Do not repeat identical calls. Synthesize collected data and conclude."
                ),
                action="suppress",
                suggested_fix="Synthesize existing observation without repeating call.",
            )

        return GuardrailVerdict(allowed=True, guard_name="AntiOscillationGuard", reason="OK")

    def record(self, sig: str) -> None:
        self._history.append(sig)
        self._counts[sig] = self._counts.get(sig, 0) + 1
        self._batch_cycle_guard.record(sig)

    def reset(self) -> None:
        self._history.clear()
        self._counts.clear()
        self._last_sig = None
        self._consecutive_count = 0
        self._batch_cycle_guard.reset()
        self._batch_cycle_guard.reset()


class MonotonicRiskGuard:
    """Memblokir tindakan eksekusi jika status risiko sistem telah menandai penolakan/pause."""

    def evaluate(
        self, tool_name: str, args: Dict[str, Any], context: Optional[Dict[str, Any]] = None
    ) -> GuardrailVerdict:
        ctx = context or {}
        is_risk_denied = bool(ctx.get("risk_denied") or ctx.get("is_risk_denied"))
        is_trading_paused = bool(ctx.get("trading_paused") or ctx.get("system_paused") or ctx.get("kill_switch"))

        is_active_order = False
        if tool_name == "submit_asset_analysis":
            decision = str(args.get("decision") or "").lower().strip()
            if decision in ("buy", "sell"):
                is_active_order = True
        elif tool_name in ("place_order", "propose_action"):
            act_type = str(args.get("action_type") or args.get("action") or "").lower().strip()
            if act_type in ("place_order", "buy", "sell", ""):
                is_active_order = True

        if is_active_order:
            if is_trading_paused:
                return GuardrailVerdict(
                    allowed=False,
                    guard_name="MonotonicRiskGuard",
                    reason="Trading system is currently PAUSED or under circuit breaker. Order proposals are strictly blocked.",
                    action="reject",
                )
            if is_risk_denied:
                return GuardrailVerdict(
                    allowed=False,
                    guard_name="MonotonicRiskGuard",
                    reason="RiskGate has already monotonic-denied trade execution for this cycle. Active order blocked.",
                    action="reject",
                )

        return GuardrailVerdict(allowed=True, guard_name="MonotonicRiskGuard", reason="OK")


class ReadBeforeActGuard:
    """Memastikan agen membaca data pasar/teknikal sebelum menyerahkan kesimpulan analisis atau order."""

    def __init__(self):
        self._read_tools_called: Set[str] = set()

    def record_call(self, tool_name: str) -> None:
        if (
            tool_name in DATA_READ_TOOLS or tool_name.startswith(("get_", "read_", "query_", "fetch_", "search_"))
        ) and tool_name not in TERMINAL_ACTION_TOOLS:
            self._read_tools_called.add(tool_name)

    def evaluate(
        self, tool_name: str, args: Dict[str, Any], context: Optional[Dict[str, Any]] = None
    ) -> GuardrailVerdict:
        if tool_name in TERMINAL_ACTION_TOOLS:
            decision = str(args.get("decision") or args.get("action") or "").lower().strip()
            if decision in ("avoid", "wait", "hold", "neutral", "pass", "no_trade"):
                return GuardrailVerdict(allowed=True, guard_name="ReadBeforeActGuard", reason="OK")

            ctx = context or {}
            stage_name = str(ctx.get("stage_name") or ctx.get("stage") or "").lower()
            is_fundamental_stage = (
                "fundamental" in stage_name or "stage1" in stage_name or tool_name == "submit_fundamental_brief"
            )
            has_prefetched = bool(
                ctx.get("prefetch_satisfied_tools")
                or ctx.get("has_prefetched_data")
                or ctx.get("raw_bundle_data")
                or ctx.get("user_has_prefetched_bundle")
                or ctx.get("has_read_tools_available") is False
                or is_fundamental_stage
                or len(self._read_tools_called) > 0
            )
            if has_prefetched:
                return GuardrailVerdict(allowed=True, guard_name="ReadBeforeActGuard", reason="OK")

            hint_tools = (
                "get_fedwatch_probabilities, get_treasury_yields, get_dxy"
                if is_fundamental_stage
                else "get_price_history, get_open_positions, get_atr"
            )
            return GuardrailVerdict(
                allowed=False,
                guard_name="ReadBeforeActGuard",
                reason=(
                    f"Action '{tool_name}' invoked without any prior market/data reads. "
                    f"You MUST query real-time data (e.g. {hint_tools}) "
                    f"before submitting analysis or proposing trades."
                ),
                action="nudge",
                suggested_fix="Call a market data tool first before taking action.",
            )

        return GuardrailVerdict(allowed=True, guard_name="ReadBeforeActGuard", reason="OK")

    def reset(self) -> None:
        self._read_tools_called.clear()


class MandatorySizingGuard:
    """Memastikan parameter ukuran lot atau kalkulasi sizing valid saat mengajukan order."""

    def evaluate(
        self, tool_name: str, args: Dict[str, Any], context: Optional[Dict[str, Any]] = None
    ) -> GuardrailVerdict:
        if tool_name == "place_order":
            params = args.get("params") or args
            lots = None
            for key in ("lot_size", "lots", "volume"):
                if key in params and params[key] is not None:
                    lots = params[key]
                    break
            risk_pct = params.get("risk_percent") if params.get("risk_percent") is not None else params.get("risk_pct")

            if lots is None and risk_pct is None:
                return GuardrailVerdict(
                    allowed=False,
                    guard_name="MandatorySizingGuard",
                    reason="Order proposal lacks mandatory position sizing parameters ('lot_size' or 'risk_percent').",
                    action="reject",
                    suggested_fix="Specify valid lot_size (>0.01) or risk_percent (e.g. 1.0%).",
                )
            if lots is not None:
                try:
                    lot_val = float(lots)
                    if lot_val <= 0:
                        return GuardrailVerdict(
                            allowed=False,
                            guard_name="MandatorySizingGuard",
                            reason=f"Invalid lot_size {lot_val}: must be strictly positive.",
                            action="reject",
                        )
                except ValueError, TypeError:
                    return GuardrailVerdict(
                        allowed=False,
                        guard_name="MandatorySizingGuard",
                        reason=f"Malformed lot_size: {lots}",
                        action="reject",
                    )
        elif tool_name == "propose_action":
            params = args.get("params") or args
            lots = params.get("lot_size") or params.get("lots")
            if lots is not None:
                try:
                    lot_val = float(lots)
                    if lot_val <= 0:
                        return GuardrailVerdict(
                            allowed=False,
                            guard_name="MandatorySizingGuard",
                            reason=f"Invalid lot_size {lot_val}: must be strictly positive.",
                            action="reject",
                        )
                except ValueError, TypeError:
                    return GuardrailVerdict(
                        allowed=False,
                        guard_name="MandatorySizingGuard",
                        reason=f"Malformed lot_size: {lots}",
                        action="reject",
                    )

        return GuardrailVerdict(allowed=True, guard_name="MandatorySizingGuard", reason="OK")


class ToolGuardrailController:
    """
    Unified Tool Guardrail Controller.
    Mengorkestrasi seluruh guard keselamatan tool untuk AgentHarness dan ChatAgent.
    """

    def __init__(self, settings: Optional[Dict[str, Any]] = None):
        self.settings = settings or {}
        repeat_thresh = int(self.settings.get("repeat_tool_suppress_threshold", 2))
        self.anti_oscillation = AntiOscillationGuard(threshold=repeat_thresh)
        self.monotonic_risk = MonotonicRiskGuard()
        self.read_before_act = ReadBeforeActGuard()
        self.read_before_mutate = ReadBeforeMutateGuard()
        self.mandatory_sizing = MandatorySizingGuard()
        self.category_turn_cap = CategoryTurnCapGuard()
        sec_cfg = self.settings.get("security")
        denial_thresh = (
            sec_cfg.get("denial_breaker_threshold", 5)
            if isinstance(sec_cfg, dict) and "denial_breaker_threshold" in sec_cfg
            else self.settings.get("denial_breaker_threshold", 3)
        )
        self.denial_breaker = DenialCircuitBreakerGuard(threshold=int(denial_thresh))
        self.transient_error_budget = TransientToolErrorBudget(
            max_identical_errors=int(self.settings.get("transient_error_budget", 2))
        )
        self.plan_mode = PlanModeGuard()

    def record_denial(self) -> bool:
        """Record an external or internal denial/rejection event."""
        return self.denial_breaker.record_denial()

    @property
    def max_repeated_error_signature_count(self) -> int:
        """Maximum identical `(target, error_signature)` streak observed since last reset/recovery."""
        return self.transient_error_budget.max_repeated_error_signature_count

    def record_transient_error(
        self, tool_name: str, args: Optional[Dict[str, Any]] = None
    ) -> tuple[int, Optional[str]]:
        """Record a non-security transient execution failure without tripping the security breaker."""
        return self.transient_error_budget.record_error(tool_name, args)

    def record_error_signature(
        self,
        tool_name: str,
        args: Optional[Dict[str, Any]],
        error_output: Any,
    ) -> tuple[int, Optional[str]]:
        """Track normalized `(target, error_signature)` streaks across edit-test-fail cycles."""
        return self.transient_error_budget.record_error_signature(tool_name, args, error_output)

    def record_command_success(self, tool_name: str, args: Optional[Dict[str, Any]] = None) -> None:
        """Clear error-signature streaks for `tool_name` + `args` when execution recovers."""
        self.transient_error_budget.clear_target_error_signatures(tool_name, args)

    def record_success(self) -> None:
        """Record a successful advancing tool execution."""
        self.denial_breaker.record_success()

    def validate_tool_call(
        self,
        tool_name: str,
        args: Dict[str, Any],
        context: Optional[Dict[str, Any]] = None,
    ) -> GuardrailVerdict:
        """Validasi menyeluruh panggilan tool sebelum dieksekusi."""
        return validate_controller_tool_call(self, tool_name, args, context=context)

    def record_tool_call(self, tool_name: str, args: Dict[str, Any], result: Any = None) -> None:
        """Catat eksekusi tool untuk memperbarui state pembacaan dan penghitungan kuota."""
        record_controller_tool_call(self, tool_name, args, result=result)

    def reset_turn(self) -> None:
        """Reset per-turn counters."""
        self.category_turn_cap.reset()

    def reset_interactive_turn(self) -> None:
        """Reset per-message loop guards while preserving cross-turn session state (e.g. plan_mode)."""
        self.anti_oscillation.reset()
        self.category_turn_cap.reset()
        self.denial_breaker.reset()
        self.transient_error_budget.reset()

    def reset_all(self) -> None:
        """Reset seluruh guard (misal: siklus baru dimulai)."""
        self.anti_oscillation.reset()
        self.read_before_act.reset()
        self.read_before_mutate.reset()
        self.category_turn_cap.reset()
        self.denial_breaker.reset()
        self.transient_error_budget.reset()


__all__ = [
    "AntiOscillationGuard",
    "BatchCycleGuard",
    "CategoryTurnCapGuard",
    "DATABASE_IMMUTABLE_TABLES",
    "DATA_READ_TOOLS",
    "DenialCircuitBreakerGuard",
    "GuardrailVerdict",
    "MandatorySizingGuard",
    "MonotonicRiskGuard",
    "PlanModeGuard",
    "ReadBeforeActGuard",
    "ReadBeforeMutateGuard",
    "TERMINAL_ACTION_TOOLS",
    "TOOL_CATEGORIES",
    "ToolCallSignature",
    "ToolGuardrailController",
    "TransientToolErrorBudget",
]
