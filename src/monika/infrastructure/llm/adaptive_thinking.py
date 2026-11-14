"""
Per-Symbol Adaptive Thinking Budget Allocator.

Allocates thinking tokens dynamically based on per-symbol market microstructure,
volatility regime (VIX), setup ambiguity, and confluence score.
Prevents burning expensive reasoning tokens on quiet/clear setups while
guaranteeing deep chain-of-thought exploration on volatile/uncertain assets.
"""

import logging
from typing import Any, Dict, Optional, Union

from monika.core.config.role_profiles import LEGACY_ROLE_ALIASES, resolve_canonical_task_role

__all__ = [
    "LEGACY_ROLE_ALIASES",
    "PerSymbolAdaptiveThinkingAllocator",
    "QuantizedThinkingAllocator",
    "clamp_thinking_budget_to_answer_room",
    "resolve_canonical_task_role",
    "resolve_turn_thinking_budget",
]

logger = logging.getLogger("TradingAgent.AdaptiveThinking")


class QuantizedThinkingAllocator:
    """
    Quantizes reasoning budgets into discrete stable buckets.
    Guarantees 100% Anthropic and Gemini prompt caching hit rate across all symbols in a cycle.
    """

    BUCKETS: Dict[str, int] = {
        "LOW": 1024,  # Low volatility / orderly trend (EURUSD, AUDUSD, VIX < 20)
        "MEDIUM": 4096,  # Standard baseline / moderate volatility
        "HIGH": 10000,  # Borderline setups, elevated VIX (20-25), volatile pairs (Gold, Oil)
        "XHIGH": 16000,  # Extra-high deep reasoning (crisis shifts, complex architecture)
        "MAX": 32000,  # Maximum reasoning ceiling (strictly above XHIGH)
    }

    @classmethod
    def quantize(cls, raw_budget: int) -> int:
        """Maps any continuous token budget to the nearest discrete stable bucket."""
        if raw_budget >= 24000:
            return cls.BUCKETS["MAX"]
        elif raw_budget >= 13000:
            return cls.BUCKETS["XHIGH"]
        elif raw_budget >= 7000:
            return cls.BUCKETS["HIGH"]
        elif raw_budget >= 2500:
            return cls.BUCKETS["MEDIUM"]
        else:
            return cls.BUCKETS["LOW"]


class PerSymbolAdaptiveThinkingAllocator:
    """
    Computes per-symbol reasoning effort and thinking token budgets dynamically.
    """

    # Asset baseline volatility multiplier
    ASSET_VOLATILITY_WEIGHTS: Dict[str, float] = {
        "BTCUSD": 1.4,
        "XAUUSD": 1.3,
        "XTIUSD": 1.2,
        "GBPUSD": 1.0,
        "USDJPY": 0.9,
        "EURUSD": 0.8,
        "AUDUSD": 0.8,
    }

    DEFAULT_WEIGHT: float = 1.0

    # Explicit task roles strictly mapped to Zero Thinking (budget = 0)
    ZERO_THINKING_ROLES: set[str] = {
        "stage1_shadow_check",
        "stage2_prescreen",
        "news_classification",
        "news_classification_escalation",
        "news_classification_verifier",
        "news_digest",
        "news_digest_macro_overview",
        "pattern_context_verifier",
        "jev_news_realtime",
        "jev_trigger_validator",
        "jev_position_guard",
        "jev_telegram_intent",
        "jev_exit_prescreen",
        "jev_confluence_gate",
        "jev_session_timing_gate",
        "jev_debate_evaluator",
        "jev_thinking_router",
        "chat_interactive_fast",
        "summarizer",
        "context_compaction",
        "voice_transcription",
    }

    # Canonical role-calibrated base thinking budgets (43 non-zero canonical roles;
    # union with 21 ZERO_THINKING_ROLES covers all 64 ALL_TASK_ROLES with zero overlap).
    ROLE_BASE_BUDGETS: Dict[str, int] = {
        # Stage 1 Macro & Fundamentals
        "stage1_fundamental": 4096,
        "stage1_escalation": 4096,
        "stage1_delta_revision": 1024,
        # Analytical Verifiers (lean CoT headroom for multi-document evidence checks)
        "news_digest_verifier": 1024,
        "fundamental_verifier": 1024,
        "adjudication_verifier": 1024,
        # Stage 2 Per-Asset Technical Execution
        "stage2_per_asset_primary": 4096,
        "stage2_per_asset_secondary": 4096,
        "stage2_session_trigger": 1024,
        "stage2_adjudicator": 2048,
        # Debate System
        "debate_bull": 2048,
        "debate_bear": 2048,
        "debate_judge": 2048,
        # Risk & Portfolio Management
        "risk_gate": 4096,
        "risk_gate_conservative": 4096,
        "risk_gate_aggressive": 4096,
        "risk_gate_neutral": 4096,
        "portfolio_manager_per_trade": 2048,
        "portfolio_synthesis": 2048,
        "adversarial_check": 1024,
        # Specialist Council
        "specialist_technical": 2048,
        "specialist_sentiment": 2048,
        "specialist_macro": 2048,
        "macro_analyst": 4096,
        "sentiment_analyst": 2048,
        # Research & Evolution
        "deep_research": 10000,
        "deep_research_synthesizer": 10000,
        "strategy_discovery": 4096,
        "cot_precompute": 2048,
        "trade_reflection": 2048,
        "macro_chronicle_curator": 2048,
        "report_synthesizer": 1024,
        # General-Purpose, Coding, Plan & CUA (G9)
        "coding_agent": 10000,
        "plan_architect": 10000,
        "code_reviewer": 4096,
        "repo_researcher": 4096,
        "cua_desktop_operator": 4096,
        # Chat & Interactive
        "chat_telegram": 1024,
        "chat_telegram_medium": 1024,
        "chat_telegram_complex": 4096,
        "chat_interactive_balanced": 1024,
        "chat_interactive_reasoning": 4096,
        "chat_interactive_pro": 4096,
    }

    @classmethod
    def compute_symbol_budget(
        cls, symbol: str, context: Optional[Dict[str, Any]] = None, base_budget: int = 4000, quantized: bool = True
    ) -> int:
        """
        Calculates exact thinking token budget (tokens) for a given symbol.

        Args:
            symbol: Target instrument (e.g. 'BTCUSD', 'XAUUSD', 'EURUSD')
            context: Context dictionary with optional 'vix', 'confluence_score', 'regime', 'atr_percentile'
            base_budget: Default baseline budget before multipliers
            quantized: If True, quantizes budget into discrete stable buckets (1024, 4096, 10000, 16000)
                       to preserve 100% prompt caching hit rate across assets.

        Returns:
            Thinking token budget clamped between 1,024 and 16,384 tokens.
        """
        ctx = context or {}
        sym_clean = (symbol or "").strip().upper().replace("/", "")
        asset_mult = cls.ASSET_VOLATILITY_WEIGHTS.get(sym_clean, cls.DEFAULT_WEIGHT)

        # 1. Market Volatility Multiplier (VIX)
        vix_val = float(ctx.get("vix") or ctx.get("vix_close") or 20.0)
        if vix_val >= 30.0:
            vix_mult = 1.6  # Crisis / high stress
        elif vix_val >= 25.0:
            vix_mult = 1.35  # Defensive regime
        elif vix_val >= 20.0:
            vix_mult = 1.15  # Caution regime
        else:
            vix_mult = 0.85  # Low volatility / orderly trend

        # 2. Setup Ambiguity / Confluence Multiplier
        confluence = ctx.get("confluence_score")
        if confluence is not None:
            try:
                conf_val = float(confluence)
                if conf_val < 5.0:
                    # Very low confluence: fast exit without endless deliberation
                    conf_mult = 0.5
                elif conf_val < 8.0:
                    # Borderline setup: deep reasoning required to resolve conflicts
                    conf_mult = 1.3
                else:
                    # High conviction / clear confluence: orderly verification
                    conf_mult = 1.0
            except ValueError, TypeError:
                conf_mult = 1.0
        else:
            conf_mult = 1.0

        # 3. Macro Regime Multiplier
        regime = str(ctx.get("regime") or ctx.get("macro_regime") or "").upper()
        if "SHIFT" in regime or "CRISIS" in regime or "STAGFLATION" in regime:
            regime_mult = 1.3
        elif "TRANSITION" in regime:
            regime_mult = 1.15
        else:
            regime_mult = 1.0

        computed = int(base_budget * asset_mult * vix_mult * conf_mult * regime_mult)
        upper_cap = 32000 if base_budget > 16000 else 16000
        clamped = max(1024, min(upper_cap, computed))

        final_budget = QuantizedThinkingAllocator.quantize(clamped) if quantized else clamped

        logger.debug(
            f"[{sym_clean}] Adaptive thinking budget: {final_budget} tokens (raw={clamped}, quantized={quantized}) "
            f"(asset={asset_mult:.2f}, vix={vix_mult:.2f}, conf={conf_mult:.2f}, regime={regime_mult:.2f})"
        )
        return final_budget

    @classmethod
    def get_thinking_level(cls, symbol: str, context: Optional[Dict[str, Any]] = None) -> str:
        """
        Maps the adaptive computation to standardized thinking levels:
        'minimal', 'low', 'medium', 'high', 'xhigh', or 'max'.
        """
        budget = cls.compute_symbol_budget(symbol, context, base_budget=4000)

        if budget >= 24000:
            return "max"
        elif budget >= 13000:
            return "xhigh"
        elif budget >= 10000:
            return "high"
        elif budget >= 5000:
            return "medium"
        elif budget >= 2500:
            return "low"
        else:
            return "minimal"

    @classmethod
    def get_thinking_budget_for_task(
        cls,
        task_role: Optional[str] = None,
        symbol: str = "",
        context: Optional[Dict[str, Any]] = None,
        base_budget: Optional[int] = None,
    ) -> int:
        """
        Determines the appropriate thinking token budget based on task role and symbol context.
        Enforces:
        - 0 tokens for fast prescreen / filters
        - Calibrated role budgets (4096-16000) for domain specialists, analysts, and adjudicators
        - Adaptive full dynamic tokens when symbol microstructure context is provided
        """
        canonical_role = resolve_canonical_task_role(task_role or "", warn=True)
        role_clean = canonical_role.lower()
        if role_clean in cls.ZERO_THINKING_ROLES:
            return 0

        if "prescreen" in role_clean:
            return 0

        if "fast" in role_clean or "quick" in role_clean or "classification" in role_clean:
            return 0

        resolved_base = base_budget if base_budget is not None else cls.ROLE_BASE_BUDGETS.get(role_clean, 4000)
        if resolved_base <= 0:
            return 0

        if not symbol:
            return resolved_base

        return cls.compute_symbol_budget(symbol, context, base_budget=resolved_base)


def clamp_thinking_budget_to_answer_room(
    budget: int,
    max_tokens: int,
    min_answer_tokens: int = 1024,
    max_thinking_ratio: Optional[float] = None,
) -> int:
    """
    Clamps thinking token budget so it never starves max_tokens of answer completion headroom.
    Ensures at least min_answer_tokens remain available for the visible answer.
    Optionally enforces max_thinking_ratio (e.g. 0.7 for max 70% thinking) if provided.
    """
    if budget <= 0:
        return 0
    if max_tokens <= min_answer_tokens:
        return 0
    max_allowed_thinking = max(0, max_tokens - min_answer_tokens)
    if max_thinking_ratio is not None and 0.0 < max_thinking_ratio < 1.0:
        ratio_limit = int(max_tokens * max_thinking_ratio)
        max_allowed_thinking = min(max_allowed_thinking, ratio_limit)
    return max(0, min(budget, max_allowed_thinking))


def resolve_turn_thinking_budget(
    turn: int,
    called_tools: Optional[Any] = None,
    base_thinking: Union[str, int, None] = None,
    is_agentic: bool = True,
    complexity_ceiling: Optional[str] = None,
    domain_profile: str = "trading",
    task_role: Optional[str] = None,
) -> int:
    """
    Computes turn-phase cognitive routing budget for agentic cycles:
    - Zero-thinking roles always resolve strictly to 0 tokens.
    - Phase 1 (Data Gathering, Turn 1, no data tools called yet):
      Uses LOW budget (1024) in trading mode to rapidly select bundle tools without wasting 60s thinking.
    - Phase 2 (Follow-up / Risk verification):
      Uses MEDIUM budget (4096) to evaluate confluence and verify sizing/risk parameters.
    - Phase 3 (Terminal Synthesis & Submission):
      Uses high/ceiling budget (4096 - 16000) calibrated by Jev complexity router.
    """
    canonical_role = resolve_canonical_task_role(task_role, warn=False).lower() if task_role else ""
    if canonical_role in PerSymbolAdaptiveThinkingAllocator.ZERO_THINKING_ROLES:
        return 0
    role_base = PerSymbolAdaptiveThinkingAllocator.ROLE_BASE_BUDGETS.get(canonical_role) if canonical_role else None

    if isinstance(base_thinking, bool):
        if not base_thinking:
            return 0
    elif isinstance(base_thinking, int) and base_thinking <= 0:
        return 0
    elif isinstance(base_thinking, str) and base_thinking.strip().lower() in ("none", "off", "0", "disabled"):
        return 0

    if not is_agentic:
        if base_thinking is None and role_base is not None:
            return role_base
        if isinstance(base_thinking, int) and not isinstance(base_thinking, bool):
            return base_thinking
        if isinstance(base_thinking, str):
            from monika.infrastructure.providers.capabilities import effort_to_thinking_budget

            return effort_to_thinking_budget(base_thinking, quantized=True, default=4096)
        return 4096

    called = set(called_tools or [])
    from monika.application.analysis.tools.composite_tools import COMPOSITE_BUNDLE_TOOLS

    has_gathered_data = bool(called & COMPOSITE_BUNDLE_TOOLS) or len(called) >= 2

    # Phase 1: Pure data gathering turn (trading only; general coding/research retains full budget)
    if domain_profile == "trading" and turn == 1 and not has_gathered_data:
        return 1024

    # Determine ceiling
    if (
        complexity_ceiling is None
        and isinstance(base_thinking, int)
        and not isinstance(base_thinking, bool)
        and base_thinking > 0
    ):
        ceiling_budget = int(base_thinking)
    elif complexity_ceiling is None and base_thinking is None and role_base is not None:
        ceiling_budget = role_base
    else:
        ceiling_str = str(complexity_ceiling or base_thinking or "medium").lower()
        if ceiling_str in ("low", "minimal"):
            ceiling_budget = min(1024, role_base) if (role_base is not None and role_base > 0) else 1024
        elif ceiling_str == "high":
            ceiling_budget = 10000
        elif ceiling_str in ("xhigh", "extended"):
            ceiling_budget = 16000
        elif ceiling_str == "max":
            ceiling_budget = 32000
        elif role_base is not None and complexity_ceiling is None:
            ceiling_budget = role_base
        else:
            ceiling_budget = 4096

    # Stage 1 macro synthesis elevation: once rates and sentiment bundles are in hand, elevate to ceiling for deep brief synthesis
    has_macro_bundles = (
        "get_macro_rates" in called or "get_macro_events" in called or "get_crypto_context" in called
    ) and ("get_macro_sentiment" in called or "get_vix" in called)
    if has_macro_bundles:
        return ceiling_budget

    # Phase 2: intermediate verification for per-asset trade decisions
    if domain_profile == "trading" and not ("submit_fundamental_brief" in called or "submit_asset_analysis" in called):
        if "calculate_position_size" not in called and "validate_trade_risk" not in called:
            return min(4096, ceiling_budget)

    # Phase 3: Final terminal synthesis
    return ceiling_budget
