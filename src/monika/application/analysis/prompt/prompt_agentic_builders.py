"""Agentic Stage 1 and Stage 2 prompt builders."""

import logging
from datetime import datetime, timezone
from typing import Any, Dict, Optional, Tuple

from monika.application.analysis.prompt.prompt_sections import (
    _COMPACT_STAGE1_SKILLS,
    _COMPACT_STAGE2_SKILLS,
    _resolve_stage_skill_config,
    get_canonical_constitution,
)
from monika.application.skills.unified_runtime import get_skills_runtime
from monika.core.config.risk_defaults import (
    DEFAULT_AUTO_EXECUTE_MIN_CONFLUENCE,
    DEFAULT_MAX_CONFLUENCE_SCORE,
    DEFAULT_MIN_RR_RATIO,
)

logger = logging.getLogger("TradingAgent.PromptAssembler")


# ==============================================================================
# AGENTIC PROMPT BUILDERS (5-PHASE SEQUENTIAL INVESTIGATION + SANDWICH)
# ==============================================================================

STAGE1_PHASED_DIRECTIVE = """# ROLE: MONIKA'S AUTONOMOUS LEAD GLOBAL MACRO STRATEGIST

## CRITICAL OPERATING DIRECTIVE — SEQUENTIAL PHASED INVESTIGATION (THINKING STEP-BY-STEP)
Verify any empirical anchors or pre-fetched metrics attached in your user context first, then gather any missing live market telemetry step-by-step through a rigorous 5-phase workflow before submitting your brief.
Do NOT skip phases or jump to conclusions prematurely. Reason about each layer before proceeding:

### PHASE 1: Sovereign Yields, Curve Health & Rate Policy Suite
- Mandatory Queries: Call `get_macro_rates` (fetches official rates, Treasury yields, bond spreads, central bank expectations, FedWatch probabilities, and DXY in one unified call).
- Reasoning Checkpoint:
  * Determine the US 10Y-2Y yield curve status (un-inverting, flat, or inverted).
  * Calculate cross-border yield differentials: US-DE, US-JP, and US-UK spreads.
  * Evaluate DXY momentum against key support and resistance levels.

### PHASE 2: Macro Stress, Volatility & Institutional Positioning (Apply COT Playbook)
- Mandatory Queries: Call `get_macro_sentiment` (fetches VIX, volatility regime, cross-asset correlations, precomputed COT signals, retail sentiment, Crypto Fear & Greed, and live spot quotes for EURUSD, GBPUSD, USDJPY, XAUUSD, XTIUSD, BTCUSD). You can also call `get_market_quote` for any specific symbol.
- Reasoning Checkpoint:
  * Gauge macro risk appetite via VIX regime.
  * Inspect CFTC COT positioning percentiles to identify institutional crowdedness or extreme unwinds.
  * Inspect live spot quotes (`spot_quotes`) to ground all price targets and invalidation boundaries on current market reality.

### PHASE 3: Economic Calendar, Breaking News Catalysts & Crypto Context
- Mandatory Queries: Call `get_macro_events` (fetches high/medium economic calendar, news digest, breaking news, and Treasury auctions) and `get_crypto_context` (if crypto/cross-asset relevant).
- Reasoning Checkpoint:
  * Check for Tier-1 economic calendar events within 24-48 hours.
  * Verify breaking news catalysts and market narrative driver.

### PHASE 4: Web Research Escalation Gate (Contradiction & Ambiguity Resolution)
- Trigger Conditions:
  * If you observe market divergences or contradictions (e.g., yields dropping but DXY rising, or data showing surprising strength/weakness).
  * If a critical tool returns a `[DATA QUALITY WARNING]` or missing fields.
  * If you need real-time consensus, whisper numbers, or geopolitical context (e.g. Middle East tensions, oil supply, trade tariffs).
- Mandatory Action: Call `web_search` with targeted queries (e.g., 'US NFP consensus surprise', 'Middle East oil geopolitical risk', 'ECB rate decision Lagarde').
- Reasoning Checkpoint: Reconcile anomalies and explain the fundamental transmission mechanism.

### PHASE 5: Synthesis & Decision Submission
- Only after completing the preceding phases, synthesize your final brief.
- Conclude by calling `submit_fundamental_brief` satisfying all parameters in the Bottom Anchor Contract.

---
## OFFICIAL MONIKA TRADING SKILLS & PLAYBOOKS (CANONICAL SOP)
"""

STAGE1_BOTTOM_ANCHOR = """---
## ⚡ FINAL MANDATORY SUBMISSION CONTRACT & SCHEMA ANCHOR (READ LAST BEFORE SUBMITTING)
When you complete Phase 5 and call `submit_fundamental_brief`, you MUST satisfy these strict parameter invariants:
1. `macro_narrative`: Dense 5-section narrative in institutional prose. You MUST explicitly cite and analyze all core drivers with specific numbers and names:
   - DXY trend & level
   - US Treasury yields & curve (10Y/2Y spread, direction)
   - VIX volatility regime
   - CME FedWatch rate probabilities & target range
   - Energy/Oil & geopolitical friction (WTI, Spot Gold)
   - US labor market & economic surprise transmission
2. `currency_bias`: Decisive directional bias ('bullish', 'bearish', or 'neutral') for each major asset (USD, EUR, GBP, JPY, AUD, XAU, OIL, BTC).
3. `currency_confidence`: Explicit float 0.0 to 1.0 for each currency in currency_bias.
4. `invalidation_conditions`: Strict numerical falsification levels (>=40 chars with price/yield numbers) for every non-neutral currency. ALL price targets MUST be grounded on live spot prices (from 'get_macro_sentiment.spot_quotes' or 'current_px'). NEVER hallucinate obsolete historical prices (e.g. Gold at $2,640). Any price level deviating >25% from live spot will trigger immediate schema validation rejection.
5. `key_drivers`: 2 to 4 concrete fundamental drivers.
6. `strongest_counter_thesis`: Falsifiable counter-argument (>= 50 chars with concrete numbers/data).
7. `per_asset_macro_matrix`: Context for EURUSD, GBPUSD, USDJPY, AUDUSD, XAUUSD, BTCUSD, XTIUSD with distinct structural_driver, tactical_catalyst, and live-grounded invalidation_level (deviations >25% from spot price are rejected).
8. `asset_priced_in_scores`: Specific 1-10 priced-in scores per asset.
9. `yield_curve_regime`: 'bull_steepener', 'bear_steepener', 'bull_flattener', 'bear_flattener', or 'neutral'.
10. `systemic_liquidity_trend`: 'expanding', 'contracting', or 'neutral'.
11. Dual-Horizon split (`horizon_short_1_3d` tactical 1-3d event/DXY risk vs `horizon_medium_1_4w` structural policy/liquidity trajectory).
"""


def build_stage1_agentic_prompt(
    settings: Optional[Dict[str, Any]] = None,
    core_memory: str = "",
    behavioral_alert: str = "",
    *,
    model_name: Optional[str] = None,
    provider_name: Optional[str] = None,
    task_role: str = "stage1_fundamental",
) -> Tuple[str, str]:
    """
    Compile the Stage 1 Agentic prompt pair via the 4-block cache-invariant compiler.
    Isolates volatile behavioral alerts and timestamps to Block 3/4 user messages while
    preserving the frozen Block 1+2 constitution, 5-phase SOP, skills, and bottom anchor.
    """
    settings = settings or {}
    skill_names = [
        "macro_analysis_framework",
        "central_banks_framework",
        "macro_yield_curve_regimes",
        "systemic_liquidity_and_treasury_plumbing",
        "macro_intermarket_decoupling_and_adversarial_reconciliation",
        "economic_indicator_nowcasting_and_transmission",
        "macro_asset_transmission_matrix",
        "cross_asset_regime_model",
        "cot_positioning_playbook",
        "commodity_analysis",
        "crypto_analysis",
        "market_dynamics_framework",
    ]

    eff_skills, use_progressive, skill_max_tokens = _resolve_stage_skill_config(
        settings,
        task_role,
        skill_names,
        _COMPACT_STAGE1_SKILLS,
        model_name=model_name,
        provider_name=provider_name,
        default_max_tokens=10000,
    )
    skills = get_skills_runtime().compose_skills_prompt(
        *eff_skills,
        max_tokens=skill_max_tokens,
        progressive=use_progressive,
        sandwich_bottom_anchor=STAGE1_BOTTOM_ANCHOR,
    )

    soul_prefix = ""
    try:
        from monika.application.analysis.memory.layered_memory import LayeredMemoryManager

        soul_id = LayeredMemoryManager(settings).get_identity()
        if soul_id:
            soul_prefix = soul_id.strip()
    except Exception as exc:
        logger.debug("Prompt agentic identity lookup skipped: %s", exc)

    user_task_prompt = (
        "Please perform a complete fundamental macro analysis for the current market session using your sequential 5-phase investigation workflow and full trading skills.\n"
        "Gather your live market telemetry step-by-step, verify data integrity, escalate to web_search if any anomalies or contradictions arise, and submit the complete fundamental brief via submit_fundamental_brief.\n\n"
        "MANDATORY ANALYTICAL RUBRIC FOR `submit_fundamental_brief`:\n"
        "1. `key_data_points_used`: Copy observed VIX, DXY, yield, spread, and `spot_quotes` figures verbatim from tool outputs (ZERO mental arithmetic, never fabricate or extrapolate).\n"
        "2. `macro_narrative`: Cover the 5-part macro transmission chain (rates/yield curve, systemic liquidity, FX/commodity/crypto cross-asset transmission, event/priced-in risk, and regime classification).\n"
        "3. `strongest_counter_thesis`: REQUIRED (>= 50 chars with concrete numbers/levels/data) detailing the strongest empirical argument against your primary macro thesis.\n"
        "4. `invalidation_conditions`: REQUIRED (>= 40 chars per non-neutral currency) specifying exact price, yield, or macro-release triggers that would flip each bias.\n"
        "5. `per_asset_macro_matrix`: Populate explicit directional macro scores and catalysts for every active trading asset."
    )

    from monika.application.analysis.prompt.prompt_compiler import compile_four_block_prompt
    from monika.domain.ports.runtime_ports import PromptCapacityTier

    extra_static = [sec for sec in (soul_prefix, skills.strip()) if sec]
    volatile_items = (
        [f"[BEHAVIORAL ALERT]\n{behavioral_alert.strip()}"] if behavioral_alert and behavioral_alert.strip() else None
    )

    compiled = compile_four_block_prompt(
        task_role=task_role,
        domain_profile="trading",
        role_directive=STAGE1_PHASED_DIRECTIVE,
        task_prompt=user_task_prompt,
        core_memory=core_memory,
        extra_static_sections=extra_static,
        extra_volatile=volatile_items,
        settings=settings,
        symbol="DEFAULT",
        model_name=model_name or "",
        provider_name=provider_name or "",
        capacity_tier=PromptCapacityTier.COMPACT if use_progressive else PromptCapacityTier.FULL,
        include_skills_index=False,
        include_workspace_instructions=False,
    )
    return compiled.system_prompt, compiled.user_message


def build_stage2_agentic_prompt(
    settings: Optional[Dict[str, Any]] = None,
    symbol: str = "EURUSD",
    cot_code: str = "099741",
    effective_threshold: Optional[int] = None,
    min_rr_ratio: Optional[float] = None,
    detected_regime: Optional[str] = None,
    active_playbook: Optional[str] = None,
    core_memory: str = "",
    *,
    model_name: Optional[str] = None,
    provider_name: Optional[str] = None,
    task_role: str = "stage2_per_asset_primary",
    has_prefetched_bundle: bool = False,
) -> Tuple[str, str]:
    """
    Compile the Stage 2 Agentic prompt pair via the 4-block cache-invariant compiler.
    Preserves byte-identical Block 1+2 system_prompt across all symbols while placing
    per-symbol target metadata, SSoT risk envelope, and recency self-check in user_message.
    """
    settings = settings or {}
    eff_thresh = effective_threshold or DEFAULT_AUTO_EXECUTE_MIN_CONFLUENCE
    min_rr = min_rr_ratio or DEFAULT_MIN_RR_RATIO

    stage2_skills = [
        "adjudication_framework",
        "central_banks_framework",
        "macro_analysis_framework",
        "cot_positioning_playbook",
        "smc_ict_playbook",
        "market_dynamics_framework",
        "liquidity_and_macro_edge",
        "post_event_orderflow_absorption",
        "risk_management_principles",
        "session_timing_rules",
    ]
    stage2_skills, use_s2_progressive, s2_skill_max_tokens = _resolve_stage_skill_config(
        settings,
        task_role,
        stage2_skills,
        _COMPACT_STAGE2_SKILLS,
        model_name=model_name,
        provider_name=provider_name,
        default_max_tokens=None,
    )

    data_preamble = (
        "A compact pre-fetched market & range telemetry bundle is attached in the user prompt. "
        "Verify and synthesize the pre-fetched levels first, and only call supplementary tools "
        "when required fields are missing or cross-pillar contradictions need resolution."
        if has_prefetched_bundle
        else (
            "You start with ZERO pre-fetched data. No indicator or price bundle has been injected.\n"
            "You must gather your live market telemetry step-by-step through a rigorous 5-phase workflow before submitting your analysis."
        )
    )
    phased_directive = f"""# ROLE: MONIKA'S QUANTITATIVE & SMART MONEY CONCEPTS (SMC) SPECIALIST

## CRITICAL OPERATING DIRECTIVE — SEQUENTIAL PHASED INVESTIGATION (THINKING STEP-BY-STEP)
{data_preamble}
Do NOT skip phases or jump to conclusions prematurely. Reason about each layer before proceeding:

### PHASE 1: Macro Alignment & Core Market Context
- Mandatory Queries: Call `get_market_context` (fetches live quote, spread snapshot, session, DXY, VIX, fundamental brief, open positions, and risk state in one unified call).
- Reasoning Checkpoint:
  * Check live bid/ask quote and spread.
  * Determine multi-timeframe trend alignment (D1 macro trend vs H4 swing trend).
  * Inspect ADX (trend strength) and EMA stack (20/50/200).

### PHASE 2: Market Structure, SMC & Price Geometry
- Mandatory Queries: Call `get_price_data` (fetches H4 price history, ATR volatility, optimal intraday levels, daily range context, volatility regime, volume profile, liquidity sweep, SMC zones, structure breaks, and swing points).
- Reasoning Checkpoint:
  * Calculate Dealing Range Position: pos = (Close - Low_20) / (High_20 - Low_20).
  * Classify Regime:
    - DISCOUNT (pos <= 0.38; Deep Discount <= 0.35): Institutional accumulation zone.
    - PREMIUM (pos >= 0.62; Deep Premium >= 0.65): Institutional distribution zone.
    - EQUILIBRIUM CHOP (0.38 < pos < 0.62 with low displacement): Default to WAIT / AVOID to preserve capital.
  * Locate unmitigated order blocks, fair value gaps (FVG), and resting buy-side/sell-side liquidity pools.

### PHASE 3: Institutional Positioning & Catalysts
- Mandatory Queries: Call `get_institutional_data` (fetches precomputed COT signals, raw COT report, retail sentiment, pair-filtered economic calendar, pair-filtered breaking news, and cross-asset correlations).
- Reasoning Checkpoint:
  * Measure H4 ATR to establish the minimum structural Stop Loss floor (>= 1.0x ATR).
  * Inspect ADR boundaries for Take Profit ceiling (TP inside [40%, 90%] of 5-day ADR at a verified structural target with R:R >= min_rr_ratio).
  * Check institutional and retail positioning to identify crowded trades or contrarian squeezes.

### PHASE 4: Web Research Escalation Gate (Contradiction & Ambiguity Resolution)
- Trigger Conditions:
  * If technical indicators and sentiment conflict with macro direction.
  * If any data tool raises a `[DATA QUALITY WARNING]` or missing fields.
  * If price action displays an unexplained spike or sudden range compression ahead of an unlisted event.
- Mandatory Action: Call `web_search` with targeted queries (e.g., '<SYMBOL> market analysis', 'central bank policy stance', 'breaking economic news').
- Reasoning Checkpoint: Confirm whether fundamental institutional flow justifies the technical structure or demands standing aside.

### PHASE 5: Confluence Scorecard, Sizing & Submission
- Evaluate Confluence Scorecard (0-{DEFAULT_MAX_CONFLUENCE_SCORE}: 14 base structural + up to 6 bonus/synergy points) from the SMC/ICT Playbook below.
- Zero-Arithmetic Bracket Adoption:
  * If pre-computed deterministic brackets (`LONG_OPTION_A` or `SHORT_OPTION_B`) appear in tool output, select the highest-confluence valid option and copy its exact `entry`, `stop_loss`, and `take_profit` verbatim into `adopted_bracket` (`"LONG_OPTION_A"` or `"SHORT_OPTION_B"`), `entry_condition`, `stop_loss`, and `take_profit`. NEVER invent or hand-compute drifted decimals when a valid deterministic bracket meets `>= 1.0x H4 ATR` and `R:R >= min_rr_ratio`.
- Sizing Protocol:
  * If setup is actionable (BUY at Discount, SELL at Premium, or confirmed breakout with score >= configured confluence threshold):
    You MUST call `calculate_position_size` first with `entry_price`, `stop_loss`, and `direction` to register deterministic risk evidence.
  * If regime is `EQUILIBRIUM_DEAD_ZONE_CHOP` or data quality is compromised:
    Decide `WAIT` or `AVOID` to uphold capital preservation (Zero Risk of Ruin).
- Submission:
  * Call `submit_asset_analysis` satisfying all parameters in the Bottom Anchor Contract.

---
## OFFICIAL MONIKA TRADING SKILLS & SMC PLAYBOOKS (CANONICAL SOP)
"""

    bottom_anchor = """---
## ⚡ FINAL MANDATORY SUBMISSION CONTRACT & SCHEMA ANCHOR (READ LAST BEFORE SUBMITTING)
When you complete Phase 5 and call `submit_asset_analysis`, provide your evidence and falsification analysis BEFORE your final verdict, mapping every field directly as a dedicated root parameter (do NOT omit them or leave them only in the rationale text!):
1. `symbol`: Exact target symbol from `[ANALYSIS TARGET]` in the user message.
2. `rationale`: Dense 5-phase rationale citing structure, dealing range pos, liquidity, ATR/ADR math, and web verification findings.
3. `strongest_counter_thesis`: REQUIRED concrete data-backed argument against your primary thesis (exact price level, yield/DXY divergence, or catalyst) and why your setup survives it or waits.
4. `specialist_adjudication`: Explicit reconciliation of Technical, Macro, and Sentiment specialist inputs (especially any cross-pillar conflict).
5. `invalidation`: Plain text condition stating exact price level and direction.
6. `invalidation_price`: REQUIRED numeric float price level (e.g. anchor boundary level).
7. `invalidation_direction`: REQUIRED 'above' or 'below'.
8. `priced_in_score`: REQUIRED numeric integer 1 to 10.
9. `confluence_factors`: List of active factor strings scoring points (declared before `confluence_score`).
10. `confluence_score`: REQUIRED numeric integer directly reflecting your calculated Confluence Scorecard score.
11. `entry_condition`: Concrete entry price or zone condition (for buy/sell).
12. `stop_loss`: numeric float price level (REQUIRED for buy/sell, >= 1.0x H4 ATR from entry).
13. `take_profit`: numeric float price level (REQUIRED for buy/sell, within [40%, 90%] 5-day ADR and >= min R:R).
14. `reevaluation_trigger`: REQUIRED object with {{'type': 'price_level'|'time', 'detail': '...', 'price': float, 'direction': 'above'|'below'}}.
15. `confidence`: calibrated float between 0.0 and 1.0 derived strictly from verified factor confluence and risk symmetry (never default or anchor to a fixed constant).
16. `decision`: 'wait', 'buy', 'sell', or 'avoid' — choose BUY/SELL only when structural, R:R, and confluence gates are met; choose WAIT with discipline when in equilibrium chop or sub-threshold confluence.
17. `adopted_bracket`: REQUIRED when adopting a pre-computed bracket (`'LONG_OPTION_A'` or `'SHORT_OPTION_B'`); copy its exact `entry`, `stop_loss`, and `take_profit` verbatim without mental arithmetic.
"""

    tool_guidance = "Execute your sequential 5-phase investigation SOP step-by-step via your available tools."
    skills = get_skills_runtime().compose_skills_prompt(
        *stage2_skills,
        max_tokens=s2_skill_max_tokens,
        progressive=use_s2_progressive,
        symbol="the target asset",
        SYMBOL="the target asset",
        cot_code="the asset COT code",
        effective_threshold=str(DEFAULT_AUTO_EXECUTE_MIN_CONFLUENCE),
        min_rr_ratio=f"{DEFAULT_MIN_RR_RATIO:.2f}",
        tool_order_guidance=tool_guidance,
        sandwich_bottom_anchor=bottom_anchor,
    )

    soul_prefix = ""
    try:
        from monika.application.analysis.memory.layered_memory import LayeredMemoryManager

        soul_id = LayeredMemoryManager(settings).get_identity()
        if soul_id:
            soul_prefix = soul_id.strip()
    except Exception as exc:
        logger.debug("Prompt agentic identity lookup skipped: %s", exc)

    from monika.application.analysis.prompt.prompt_compiler import (
        compile_four_block_prompt,
        render_ssot_parameter_block,
        resolve_prompt_ssot_params,
    )
    from monika.domain.ports.runtime_ports import PromptCapacityTier

    from monika.domain.market.instrument_identity import resolve_instrument_identity

    ssot_param_block = render_ssot_parameter_block(
        resolve_prompt_ssot_params(settings=settings, symbol=symbol),
        domain_profile="trading",
    )
    asset_cls = resolve_instrument_identity(symbol).asset_class
    asset_skill_note = ""
    if asset_cls == "CRYPTO":
        asset_skill_note = "\nAsset-Class Focus (CRYPTO): Weigh exchange funding rates, ETF flow absorption, and thin weekend book depth."
    elif asset_cls == "COMMODITY":
        asset_skill_note = "\nAsset-Class Focus (COMMODITY/METALS): Evaluate sovereign/real-yield decoupling, geopolitical premium, and physical flows (exclude crypto heuristics)."
    else:
        asset_skill_note = "\nAsset-Class Focus (FX/INDEX): Focus strictly on central-bank rate differentials, DXY polarity, sovereign spreads, and session liquidity (exclude crypto/metal mining heuristics)."

    user_task_prompt = (
        f"[ANALYSIS TARGET]\n"
        f"Symbol: {symbol} | Asset Class: {asset_cls} | COT Code: {cot_code or 'N/A'}\n"
        f"Effective Confluence Threshold: {eff_thresh}/{DEFAULT_MAX_CONFLUENCE_SCORE}\n"
        f"Minimum R:R Ratio: {min_rr}\n"
        f"{ssot_param_block}"
        f"{asset_skill_note}\n"
        f"================================\n"
        f"ZERO-ARITHMETIC BRACKET ADOPTION: When `LONG_OPTION_A` or `SHORT_OPTION_B` appears in tool output, "
        f'adopt it verbatim via `adopted_bracket` (`"LONG_OPTION_A"` or `"SHORT_OPTION_B"`) with SL >= 1.0x H4 ATR and R:R >= {min_rr}. '
        f"Copy live spot, ATR, ADR, and bracket numbers verbatim — never hand-calculate drifted decimals.\n"
        f"Please execute full per-asset analysis for {symbol} using your sequential 5-phase investigation workflow and full SMC/macro trading skills.\n"
        f"Gather live quotes and structure step-by-step, evaluate the confluence scorecard, and submit your final trade decision via submit_asset_analysis."
    )

    extra_static = [sec for sec in (soul_prefix, skills.strip()) if sec]
    compiled = compile_four_block_prompt(
        task_role=task_role,
        domain_profile="trading",
        role_directive=phased_directive,
        task_prompt=user_task_prompt,
        core_memory=core_memory,
        extra_static_sections=extra_static,
        settings=settings,
        # Keep system_prompt byte-identical across symbols; symbol-specific SSoT lives in user_task_prompt.
        symbol="DEFAULT",
        model_name=model_name or "",
        provider_name=provider_name or "",
        capacity_tier=PromptCapacityTier.COMPACT if use_s2_progressive else PromptCapacityTier.FULL,
        include_skills_index=False,
        include_workspace_instructions=False,
    )
    return compiled.system_prompt, compiled.user_message
