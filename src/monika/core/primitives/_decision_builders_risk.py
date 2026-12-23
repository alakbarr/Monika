"""
Risk Gate, Confluence, Session Timing, and Execution Decision Model Question Builders.
"""

from typing import Union

from typesafe_sdk import Choice, Noul, Score


def build_risk_gate_neutral_questions(symbol: str = "", direction: str = "") -> dict[str, Union[Score, Noul, Choice]]:
    """
    Decision Model questions for neutral/balanced risk gate evaluation.
    Replaces generative LLM with structured score & confidence gating.
    """
    return {
        "risk_reward_balance": Score(
            instructions="Rate the risk-reward balance of this proposed trade on the target symbol (0=Unfavorable to 3=Strongly favorable):",
            criteria=[
                "0 - Unfavorable: risk outweighs potential reward given current conditions",
                "1 - Neutral: no clear edge, risk and reward roughly balanced",
                "2 - Mildly favorable: reasonable setup with acceptable risk parameters",
                "3 - Strongly favorable: clear asymmetric opportunity with well-defined risk",
            ],
        ),
        "position_sizing_appropriate": Noul(
            instructions="Is the proposed position size appropriate given current portfolio exposure and volatility for the target symbol?",
            criteria={
                "true": "Position size is within acceptable bounds considering portfolio diversification and current volatility",
                "false": "Position size is too large relative to portfolio, or creates dangerous concentration",
            },
        ),
        "timing_acceptable": Noul(
            instructions="Is the timing of this entry on the target symbol acceptable from a balanced risk perspective?",
            criteria={
                "true": "Entry at reasonable price level, not chasing, volatility conditions manageable",
                "false": "Chasing extended move, entering ahead of known high-impact event, or volatile conditions advise waiting",
            },
        ),
        "portfolio_correlation_safe": Noul(
            instructions="Would adding this trade maintain healthy portfolio diversification?",
            criteria={
                "true": "Low correlation with existing positions, adds diversification benefit",
                "false": "High correlation with existing positions, amplifies portfolio risk",
            },
        ),
        "overall_approval": Choice(
            instructions="What is the balanced risk assessment verdict for this proposed trade on the target symbol?",
            criteria={
                "approve": "Risk-reward acceptable, position sizing and timing appropriate — proceed",
                "approve_with_reduced_size": "Generally acceptable but recommend smaller position due to concentration or volatility",
                "reject": "Risk too high from balanced perspective — do not proceed",
                "defer": "Insufficient information or marginal case — escalate to conservative gate",
            },
        ),
    }


build_trade_risk_questions = build_risk_gate_neutral_questions


def build_risk_gate_conservative_questions(
    symbol: str = "", direction: str = ""
) -> dict[str, Union[Score, Noul, Choice]]:
    """
    Decision Model questions for conservative risk evaluation (capital preservation priority).
    """
    return {
        "veto_trade": Noul(
            instructions="Based on worst-case downside risk and tail risk, should this trade on the target symbol be vetoed entirely?",
            criteria={
                "true": "VETO trade: excessive exposure, recent streak loss, high correlation, or extreme downside threat",
                "false": "Do not veto: downside risk is within acceptable parameters",
            },
        ),
        "risk_level": Choice(
            instructions="What is the conservative risk severity level for the proposed trade on the target symbol?",
            criteria={
                "LOW": "Low risk — standard trade with well-protected stop loss",
                "MEDIUM": "Medium risk — moderate volatility or minor concentration concern",
                "HIGH": "High risk — elevated drawdown potential or stretched conditions",
                "CRITICAL": "Critical risk — high probability of severe loss, immediate stop run danger",
            },
        ),
        "recommended_multiplier_bucket": Choice(
            instructions="What position multiplier bucket should conservative risk permit?",
            criteria={
                "ZERO": "0.0x multiplier — complete veto / no trade",
                "MINIMAL": "0.4x multiplier — minimum permitted exposure for elevated risk",
                "STANDARD": "0.7x multiplier — standard defensive sizing",
                "NORMAL": "1.0x multiplier — full normal size (only for exceptional setups)",
            },
        ),
        "capital_protection_priority": Score(
            instructions="Rate the urgency of capital preservation in current market conditions",
            criteria=[
                "Standard conditions — normal capital allocation",
                "Elevated caution — slight risk trimming",
                "Defensive posture — preserve dry powder",
                "Maximum defense — extreme preservation mode",
            ],
        ),
    }


build_conservative_risk_questions = build_risk_gate_conservative_questions


def build_risk_gate_aggressive_questions(
    symbol: str = "", direction: str = ""
) -> dict[str, Union[Score, Noul, Choice]]:
    """
    Decision Model questions for aggressive risk persona (alpha capture & asymmetric upside).
    """
    return {
        "veto_trade": Noul(
            instructions="Is this proposed trade on the target symbol structurally flawed beyond repair?",
            criteria={
                "true": "VETO: stop loss is not beyond structure, R:R < 1.5, or trade contradicts major structural trend",
                "false": "Do not veto: setup has valid technical premise and structural edge",
            },
        ),
        "reward_asymmetry": Score(
            instructions="Rate the reward asymmetry and opportunity quality for the proposed trade on the target symbol",
            criteria=[
                "Weak asymmetry — marginal edge, skip or scale down",
                "Fair asymmetry — acceptable standard setup (R:R ~ 1.5:1)",
                "Strong asymmetry — high conviction edge with clear runway (R:R > 2.0:1)",
                "Exceptional asymmetry — prime alpha opportunity (R:R > 3.0:1)",
            ],
        ),
        "recommended_multiplier_bucket": Choice(
            instructions="What position multiplier bucket should aggressive risk recommend?",
            criteria={
                "ZERO": "0.0x multiplier — structural invalidation",
                "REDUCED": "0.75x multiplier — acceptable setup with limited upside expansion",
                "STANDARD": "1.0x multiplier — standard conviction entry",
                "AGGRESSIVE": "1.5x multiplier — strong confluence and high momentum",
                "MAXIMUM": "2.0x multiplier — exceptional asymmetric payoff setup",
            },
        ),
        "momentum_alignment": Noul(
            instructions="Does underlying higher-timeframe momentum and market structure strongly support this directional move?",
            criteria={"true": "Momentum and trend alignment verified", "false": "Counter-trend or low-momentum chop"},
        ),
    }


build_aggressive_risk_questions = build_risk_gate_aggressive_questions


def build_pattern_context_questions(
    symbol: str = "", match_date_str: str = ""
) -> dict[str, Union[Choice, Noul, Score]]:
    """
    Fast Decision Model verification of macroeconomic comparability for historical chart pattern matches.
    """
    return {
        "relevance": Choice(
            instructions="Rate the macroeconomic relevance and comparability of the historical match period to current conditions for the target symbol:",
            criteria={
                "high": "Strongly comparable macro regime, similar monetary policy cycle, and aligned volatility",
                "medium": "Partially comparable with minor diverging drivers, but structural price dynamics hold",
                "low": "Incomparable regime: opposite interest rate cycle, unprecedented crisis, or idiosyncratic dislocation",
            },
        ),
        "is_macro_driver_similar": Noul(
            instructions="Are the underlying macroeconomic drivers for the target symbol around the historical match period structurally similar to current drivers?",
            criteria={
                "true": "Similar inflation, rate trajectory, or risk sentiment environment",
                "false": "Opposite policy direction, crisis-driven distortion, or unrelated structural regime",
            },
        ),
        "adjustment_level": Choice(
            instructions="What weight/adjustment factor should be applied to this historical pattern match?",
            criteria={
                "full_weight": "1.0 - Highly comparable, full predictive validity",
                "standard_weight": "0.8 - Moderately comparable, standard historical weight",
                "reduced_weight": "0.5 - Weak comparability, reduce influence",
                "minimal_weight": "0.2 - Poor comparability, severely discount",
            },
        ),
    }


def build_confluence_gate_questions(symbol: str = "", setup_type: str = "") -> dict[str, Union[Noul, Choice, Score]]:
    """
    Sub-100ms multi-factor confluence gate before committing compute or capital to a setup.
    """
    return {
        "confluence_passed": Noul(
            instructions="Does the proposed setup on the target symbol satisfy minimal multi-factor confluence?",
            criteria={
                "true": "Confluence satisfied: technical alignment, supportive macro/regime, acceptable risk profile",
                "false": "Confluence insufficient: isolated signal, diverging indicators, or unaligned macro",
            },
        ),
        "action": Choice(
            instructions="Recommended action for the proposed setup on the target symbol:",
            criteria={
                "PROCEED": "Execute setup as planned",
                "WAIT_PULLBACK": "Direction valid but price extended — wait for retracement",
                "REJECT": "Discard setup due to lack of confirmation",
            },
        ),
        "confluence_strength": Score(
            instructions="Rate the overall multi-factor confluence strength for the target symbol",
            criteria=[
                "Weak / Marginal — only 1 primary indicator aligned",
                "Moderate — 2-3 aligned factors across technicals and regime",
                "Strong — clear multi-timeframe and multi-model alignment",
                "Exceptional — textbook confluence across technicals, fundamentals, and sentiment",
            ],
        ),
    }


def build_session_timing_questions(
    session: str = "", minutes_to_close: int = 0
) -> dict[str, Union[Noul, Choice, Score]]:
    """
    Session timing and execution window evaluation for liquidity and slippage protection.
    """
    return {
        "timing_favorable": Noul(
            instructions="Is the current timing and time-to-close favorable for opening new positions based on session state?",
            criteria={
                "true": "Active liquid trading window with tight spreads and good market depth",
                "false": "Illiquid period, rollover spread widening, or session close chop",
            },
        ),
        "liquidity_risk": Choice(
            instructions="What is the liquidity and spread widening risk in the current session?",
            criteria={
                "LOW": "Tight spreads, deep institutional liquidity",
                "MODERATE": "Normal spreads, standard retail liquidity",
                "HIGH": "Widening spreads, reduced volume (pre-news or lunch lull)",
                "ILLIQUID": "Extreme spread widening risk (session transition, rollover, holiday)",
            },
        ),
        "session_verdict": Choice(
            instructions="Execution verdict based on timing:",
            criteria={
                "OPTIMAL_WINDOW": "Prime execution window — full size allowed",
                "CAUTION_LATE_SESSION": "Late in session — caution, avoid holding through dead zone",
                "AVOID_SPREAD_WIDENING": "Do not enter now — high risk of slippage / spread spike",
            },
        ),
    }


def build_debate_evaluator_questions() -> dict[str, Union[Noul, Choice, Score]]:
    """
    Structured Decision Model evaluation of specialist debate coherence and consensus stability.
    """
    return {
        "consensus_reached": Noul(
            instructions="Did the specialists reach a coherent, non-contradictory consensus stance?",
            criteria={
                "true": "Specialist arguments converged logically with aligned conviction",
                "false": "Unresolved fundamental contradictions remain between specialist views",
            },
        ),
        "dominant_stance": Choice(
            instructions="What is the clear dominant direction resulting from the debate?",
            criteria={
                "BULLISH": "Bullish thesis dominated with superior evidence",
                "BEARISH": "Bearish thesis dominated with superior evidence",
                "NEUTRAL_WAIT": "Arguments balanced or inconclusive — wait for market resolution",
            },
        ),
        "debate_quality": Score(
            instructions="Rate the analytical rigor and cross-examination depth of the debate",
            criteria=[
                "Superficial or repetitive echo chamber",
                "Adequate standard review with minor critique",
                "Rigorous debate with strong challenge to initial thesis",
                "Exceptional dialectic synthesis exposing hidden risks",
            ],
        ),
    }


def build_exit_review_prescreen(
    symbol: str = "", direction: str = "", thesis: str = ""
) -> dict[str, Union[Noul, Score]]:
    """
    Pre-screen questions for PositionExitReviewer to avoid full Stage 2 runs if thesis remains intact.
    """
    del symbol, direction
    thesis_note = f" Original thesis: {thesis}." if thesis else ""
    return {
        "thesis_still_valid": Noul(
            instructions=(
                f"Is the original trading thesis for the open position still clearly intact given current derived metrics and market context?{thesis_note} "
                "Normal minor pullback noise (-0.15R to -0.35R, <40% of SL consumed) with intact regime, normal spread (<1.5x), low VPIN (<0.5), "
                "and no adverse catalyst IS STILL VALID. Answer false on adverse CB/macro shocks, structural invalidation/CHoCH against trade, "
                "price past SL, overdue duration, imminent tier-1 risk, or toxic microstructure."
            ),
            criteria={
                "true": "Key levels holding, thesis and regime intact, normal spread/VPIN, no contrary catalyst",
                "false": "Invalidation level breached, major contrary catalyst occurred, overdue, toxic VPIN/spread, or thesis no longer holds",
            },
        ),
        "adverse_catalyst_or_toxicity": Noul(
            instructions=(
                "Is there an active adverse breaking news catalyst, structural breakdown against direction, "
                "central bank/intervention warning, imminent FOMC/CPI uncertainty, or toxic microstructure (VPIN > 0.75 or spread > 2x)?"
            ),
            criteria={
                "true": "Active contrary catalyst, intervention alert, structural breakdown, or toxic liquidity",
                "false": "No contrary catalyst and normal trading liquidity",
            },
        ),
        "exit_urgency": Score(
            instructions="Urgency to run full Stage 2 exit review (0=clearly intact, 4=critical immediate invalidation).",
            criteria=[
                "0: Clearly intact winning or healthy trend trade",
                "1: Normal minor noise dip (-0.1R to -0.35R), thesis & regime fully intact — safe to hold",
                "2: Ambiguous / conflicting catalysts or approaching high-impact event — warrants full Stage 2 review",
                "3: Material threat — regime breakdown, H4 CHoCH against trade, or strong counter-macro shift",
                "4: Critical emergency — breaking CB shock, intervention, past SL, or extreme VPIN/spread toxicity",
            ],
        ),
    }


build_exit_prescreen_questions = build_exit_review_prescreen


def build_scenario_branch_questions() -> dict[str, Union[Choice, Score]]:
    """
    Scenario Tree branch classifier for dominant market path and conviction.
    """
    return {
        "dominant_scenario": Choice(
            instructions="Based on technical and fundamental state, which scenario is most likely for this asset?",
            criteria={
                "bull": "Bullish continuation — price likely to move higher based on structure and fundamentals",
                "bear": "Bearish continuation — price likely to move lower based on structure and fundamentals",
                "chop": "Range-bound / choppy — consolidation, no clear directional expansion",
            },
        ),
        "scenario_conviction": Score(
            instructions="How strong is the conviction for the dominant scenario?",
            criteria=[
                "Very weak — nearly equal probability across scenarios",
                "Weak — slight edge but highly uncertain",
                "Moderate — reasonable directional bias with supporting evidence",
                "Strong — clear confluence of signals supporting one direction",
                "Very strong — overwhelming evidence for directional move",
            ],
        ),
    }


def build_adversarial_check_questions(symbol: str = "") -> dict[str, Union[Choice, Noul, Score]]:
    """
    Structured Decision Model questions for adversarial trade checks.
    Avoids free-text fields and evaluates risks via typed primitives.
    """
    return {
        "approve": Noul(
            instructions="Based on the analysis and deterministic risk flags for the target symbol, is this trade proposal approved to proceed?",
            criteria={
                "true": "Trade proposal has sound logic, acceptable risk-reward, and no fatal flaws",
                "false": "Trade proposal has major flaws, contradictions, or unacceptably elevated risk",
            },
        ),
        "overall_quality": Choice(
            instructions="What is the overall analytical quality of the trade proposal?",
            criteria={
                "high": "Rigorous thesis, clear confluence, properly bounded risk",
                "medium": "Standard acceptable setup with minor reservations",
                "low": "Weak thesis, questionable levels, or unaddressed counter-arguments",
            },
        ),
        "hard_block": Noul(
            instructions="Should this trade be HARD BLOCKED due to objective, verifiable flaws (contradictions, invalid R:R, ignored invalidation)?",
            criteria={
                "true": "Objective fatal flaw detected — must block unconditionally",
                "false": "No objective disqualifying flaw",
            },
        ),
        "recommend_block": Noul(
            instructions="Is a discretionary block recommended due to low setup quality or elevated market risk?",
            criteria={
                "true": "Setup quality is poor or risk/reward is unfavorable — recommend skip",
                "false": "Risk is manageable and within tolerable limits",
            },
        ),
        "primary_risk_category": Choice(
            instructions="What is the primary risk concern for this proposed trade?",
            criteria={
                "none": "No major concerns, setup is clean",
                "rr_unfavorable": "Risk-to-reward ratio is insufficient",
                "priced_in": "Catalyst or move is already heavily priced in",
                "technical_resistance": "Entering directly into major support/resistance or liquidity pool",
                "volatility_shock": "High event risk, upcoming news shock, or VIX extreme",
                "thesis_inconsistency": "Internal contradiction in directional reasoning",
            },
        ),
    }


def build_trigger_validator_questions(symbol: str = "", trigger_type: str = "") -> dict[str, Union[Noul, Score]]:
    """
    Decision Model validation questions for trade triggers before execution.
    Decoupled from asset-specific dynamic variables for invariant schema caching.
    """
    return {
        "is_still_valid": Noul(
            instructions="Is this trade trigger still structurally valid and actionable given current price action and elapsed time in state?",
            criteria={
                "true": "Setup intact, price within valid entry tolerance, market structure holding",
                "false": "Invalidated by adverse price movement, elapsed time, or broken structure",
            },
        ),
        "invalidation_risk": Score(
            instructions="Rate the risk that this trigger has been invalidated by market regime change or adverse price action",
            criteria=[
                "No risk — setup intact",
                "Low risk — minor deviation",
                "Moderate risk — requires fresh check",
                "High risk — conditions severely invalidated",
            ],
        ),
    }


def build_thinking_tier_questions(symbol: str = "") -> dict[str, Union[Choice, Score]]:
    """
    Evaluates required reasoning complexity ceiling (low, medium, high)
    for the upcoming agentic analysis cycle. Instructions are completely static.
    """
    return {
        "complexity_tier": Choice(
            instructions="Determine required cognitive thinking depth ceiling for this analytical context:",
            criteria={
                "low": "Standard regime, low volatility, straightforward technical setup, no macro conflict.",
                "medium": "Elevated volatility, mixed signals, major economic release nearby, moderate structural conflict.",
                "high": "Crisis regime, extreme VIX, high CDS spread, fundamental narrative contradiction, severe conflict.",
            },
        ),
        "reasoning_budget_tokens": Score(
            instructions="Rate required reasoning depth tier on a linear 0-to-3 ordinal scale:",
            criteria=[
                "0 - Minimal: clean, straightforward lookup or unambiguous setup",
                "1 - Low: standard technical/macro evaluation with low conflict",
                "2 - Medium: elevated volatility, mixed signals, or multi-factor synthesis",
                "3 - High: crisis regime, severe conflict, or deep multi-step arbitration",
            ],
        ),
    }


THINKING_TIER_SCORE_TO_LEVEL: dict[int, str] = {
    0: "minimal",
    1: "low",
    2: "medium",
    3: "high",
}
