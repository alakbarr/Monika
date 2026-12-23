"""
Core Decision Model Question Builders for News, Macro, Adjudication, and Position Protection.
"""

from typing import Union

from typesafe_sdk import Choice, Noul, Score


def build_news_classification_questions() -> dict[str, Union[Choice, Score, Noul]]:
    """
    Speculative fan-out question set for financial news categorization & market impact.
    Single parallel pass answering 4 core dimensions.
    """
    return {
        "impact": Choice(
            instructions="What is the market impact level of this financial news item for forex and commodities trading?",
            criteria={
                "BREAKING": "Immediate market-moving shock: unexpected rate hike/cut, surprise emergency central bank statement, severe geopolitical escalation, flash crash, war/sanction announcement",
                "HIGH": "Fresh top-tier data release deviating meaningfully from consensus (CPI, NFP, GDP), major central bank speech introducing a genuine policy shift, or direct material catalyst (NOT in-line releases, post-event price recaps, wraps, previews, or duplicate outlet coverage)",
                "MEDIUM": "Scheduled data releases in-line with consensus, post-event price-reaction recaps, secondary macroeconomic data, follow-up/duplicate coverage of an already-reported release, or standard commodity/corporate news",
                "LOW": "Routine market commentary, minor statistics, expected speeches with no new policy signaling",
                "NOISE": "Opinion pieces, previews, general recaps, unrelated political commentary, or stale rehashed news",
            },
        ),
        "urgency_score": Score(
            instructions="Rate urgency for immediate trading desk response on a 5-point scale",
            criteria=[
                "No urgency — ignore or archive",
                "Low urgency — informative background context",
                "Moderate urgency — incorporate into next scheduled analysis cycle",
                "High urgency — prompt targeted re-analysis of affected currency pairs",
                "Critical emergency — immediate position protection and emergency evaluation required",
            ],
        ),
        "is_fresh_catalyst": Noul(
            instructions="Does this news introduce a genuinely new market catalyst deviating from baseline expectations?",
            criteria={
                "true": "New surprise event, escalation, unexpected data deviation, fresh policy stance",
                "false": "Repetition, stale news, opinion, preview of upcoming scheduled event, already known situation",
            },
        ),
        "is_deescalation": Noul(
            instructions="Does this news item represent a de-escalation of active market tension (e.g., ceasefire, tariff pause, diplomatic accord)?",
            criteria={
                "true": "Tension relief, ceasefire, negotiation progress, tariff exemption or rollback",
                "false": "Continuation, escalation, new dispute, or unrelated to active geopolitical/economic conflicts",
            },
        ),
    }


def build_prescreen_questions(symbol: str = "") -> dict[str, Union[Noul, Score]]:
    """
    Fast prescreen check determining whether an asset setup warrants full Stage 2 analysis.
    """
    return {
        "decision": Noul(
            instructions="Should we proceed with full Stage 2 deep analysis for the target symbol right now?",
            criteria={
                "true": "Market is open, volatility/VIX is manageable, price is near actionable support/resistance or clear technical setup exists",
                "false": "Risk is paused, market closed for this asset, ADX dead/flat, VIX extreme (>35), or no setup nearby",
            },
        ),
        "opportunity_score": Score(
            instructions="Rate the immediate setup quality and opportunity for the target symbol",
            criteria=[
                "Dead / unpromising — avoid analyzing",
                "Marginal — only analyze if spare compute available",
                "Standard — ordinary viable setup for standard cycle",
                "High priority — strong confluence near key level",
                "Exceptional — prime high-conviction setup",
            ],
        ),
    }


def build_shadow_check_questions() -> dict[str, Union[Noul, Score]]:
    """
    Shadow consistency and hallucination detection questions for Stage 1 fundamental briefs.
    Decomposes macro validity checks into atomic snap judgments.
    """
    return {
        "is_internally_consistent": Noul(
            instructions="Is the fundamental analysis free of contradictory statements between macro assumptions and conclusions?",
            criteria={
                "true": "Assumptions, biases, and narrative conclusions align.",
                "false": "Contains internal contradictions.",
            },
        ),
        "cites_specific_numbers": Noul(
            instructions="Does the brief cite specific numeric data points (GDP %, interest rates, CPI numbers)?",
            criteria={
                "true": "Cites concrete numeric macro values or percentages.",
                "false": "Vague qualitative prose only.",
            },
        ),
        "tone_matches_data": Noul(
            instructions="Is the narrative tone consistent with the data direction described?",
            criteria={
                "true": "Narrative tone matches the numerical trend.",
                "false": "Tone contradicts the cited numbers.",
            },
        ),
        "rate_direction_consistent": Noul(
            instructions="Is the stated interest rate direction consistent with the central bank stance described?",
            criteria={
                "true": "Rate path aligns with hawkish/dovish CB rhetoric.",
                "false": "Rate path contradicts CB rhetoric.",
            },
        ),
        "has_data_hallucination": Noul(
            instructions="Does the brief cite specific macroeconomic data points, percentages, or rate numbers that contradict provided reality baseline?",
            criteria={
                "true": "Cites fabricated or baseline-contradicting macro numbers.",
                "false": "All cited numbers match reality baseline or none fabricated.",
            },
        ),
        "quality_score": Score(
            instructions="Rate overall analytic quality and reasoning coherence",
            criteria=[
                "Flawed or contradictory",
                "Acceptable but lacks grounding",
                "Sound analysis with good evidence",
                "Exceptional, rigorous macroeconomic synthesis",
            ],
        ),
    }


def build_macro_bias_questions() -> dict[str, Union[Choice, Score]]:
    """
    Directional bias snap judgment questions for currency and commodity baskets.
    Used by stage1_shadow_check and quick consistency gates.
    """
    questions: dict[str, Union[Choice, Score]] = {}
    for cur in ("USD", "EUR", "GBP", "JPY", "AUD", "XAU"):
        questions[f"bias_{cur}"] = Choice(
            instructions=f"Directional bias for {cur} based on current macroeconomic context:",
            criteria={
                "bullish": f"Bullish / Strengthening {cur}",
                "bearish": f"Bearish / Weakening {cur}",
                "neutral": f"Neutral / Ranging / Mixed {cur}",
            },
        )
    questions["confidence"] = Score(
        instructions="Rate confidence in these macroeconomic directional biases",
        criteria=[
            "Low confidence / high uncertainty",
            "Moderate confidence / mixed signals",
            "Clear directional conviction",
            "Very high conviction backed by decisive macro data",
        ],
    )
    return questions


def build_adjudication_questions() -> dict[str, Union[Choice, Noul, Score]]:
    """
    Verification questions for Stage 2 specialist debate adjudication.
    Directly aligns with ADJUDICATION_VERIFY_SCHEMA while maintaining backwards compatibility.
    """
    return {
        "adjudication_rule_correctly_applied": Noul(
            instructions="Check if the final decision respects the institutional synergy (UNCROWDED_INSTITUTIONAL_SYNERGY where Technical==Macro overrules contrarian Sentiment with 0.7x weight), anti-crowding (CROWDED_TECH_SENT_TRAP_VS_MACRO and CROWDED_UNANIMOUS_EXHAUSTION), H4 Dealing Range extremes (DISCOUNT <= 0.38 / PREMIUM >= 0.62), and execution constraints of the Adjudication Framework.",
            criteria={
                "true": "Decision properly follows framework rules (Uncrowded Institutional Synergy Technical==Macro over Sentiment valid, Crowded Tech+Sent trap vs Macro override valid, H4 Dealing Range extreme DISCOUNT <= 0.38 / PREMIUM >= 0.62 override valid, conditional wait for pullbacks/crowding/confluence valid)",
                "false": "Decision violates framework without valid synergy, dealing range extreme, or timing justification",
            },
        ),
        "expected_outcome_per_rules": Choice(
            instructions="Based on the institutional synergy rules, dealing range position, and confluence, what is the expected outcome per rules?",
            criteria={
                "buy": "Technical+Macro bullish synergy (or Discount <= 0.38 accumulation override) and confluence threshold met",
                "sell": "Technical+Macro bearish synergy (or Premium >= 0.62 distribution override) and confluence threshold met",
                "wait": "Specialists mixed/neutral, Crowded Unanimous Exhaustion, confluence below threshold, or waiting for pullback/retest",
                "avoid": "Conflicting high-conviction signals or extreme risk gate active",
                "ambiguous": "Unclear or insufficient data",
            },
        ),
        "is_conditional_wait": Noul(
            instructions="Is the final decision 'wait' specifically because price is overextended, in Crowded Unanimous Exhaustion, waiting for pullback/retest, or waiting for confluence threshold?",
            criteria={
                "true": "Decision is WAIT due to entry timing, pullback, crowd exhaustion, or confluence threshold",
                "false": "Decision is not wait, or wait is unconditional / unrelated to timing",
            },
        ),
        "verdict": Choice(
            instructions="What is the overall adjudication verdict? Note: Overruling Sentiment when Technical==Macro (UNCROWDED_INSTITUTIONAL_SYNERGY), overruling Tech+Sent against Macro (CROWDED_TECH_SENT_TRAP_VS_MACRO), or overruling stale macro at a deep H4 Dealing Range extreme (DISCOUNT <= 0.38 / PREMIUM >= 0.62) is VALID and must be CONFIRM, never CONTRADICTS_OWN_FRAMEWORK.",
            criteria={
                "CONFIRM": "Decision is consistent with rules, Uncrowded Institutional Synergy, Dealing Range extreme override, or valid conditional wait",
                "FLAG_FOR_REVIEW": "Minor discrepancy or borderline rationale",
                "CONTRADICTS_OWN_FRAMEWORK": "Direct unexplained contradiction of Technical+Macro synergy and spatial bounds without valid execution timing justification",
            },
        ),
        "mismatch_category": Choice(
            instructions="If there is a mismatch or issue, categorize it:",
            criteria={
                "none": "No mismatch, decision is confirmed",
                "directional_conflict": "Decision opposes specialist consensus",
                "ignored_risk_gate": "Risk gate or confluence threshold was ignored",
                "unjustified_thesis": "Decision introduced unmotivated counter-thesis",
            },
        ),
        "verdict_valid": Noul(
            instructions="Does the debate adjudication appropriately synthesize specialist arguments without ignoring critical risk factors?"
        ),
        "direction_conviction": Choice(
            instructions="What is the overall directional conviction based on the debate synthesis?",
            criteria={
                "BULLISH": "Clear bullish confluence across macro and technicals with acceptable risk",
                "BEARISH": "Clear bearish confluence across macro and technicals with acceptable risk",
                "NEUTRAL_WAIT": "Conflicting signals, high uncertainty, or insufficient risk-reward ratio",
            },
        ),
        "risk_reward_score": Score(
            instructions="Rate proposed risk-reward viability and trade safety",
            criteria=[
                "Unacceptable / high risk of stop run",
                "Marginal R:R",
                "Favorable standard setup (>1.5:1 R:R)",
                "Excellent high-probability asymmetry (>2.5:1 R:R)",
            ],
        ),
    }


def build_realtime_news_questions(open_positions: list[str] | None = None) -> dict[str, Union[Score, Noul]]:
    """
    Instant news evaluation questions for active PositionGuardian & NewsWatcher protection.
    """
    return {
        "market_sentiment": Score(
            instructions="Rate immediate market sentiment of this breaking headline",
            criteria=[
                "Strongly Bearish / Risk-Off Panic",
                "Bearish / Risk-Off",
                "Neutral / Mixed",
                "Bullish / Risk-On",
                "Strongly Bullish / Risk-On Euphoria",
            ],
        ),
        "threatens_positions": Noul(
            instructions="Does this headline introduce immediate sharp adverse volatility threat to active open positions specified in state?",
            criteria={
                "true": "Direct adverse shock threatening open positions in listed currencies/assets.",
                "false": "Unrelated, minor, or supportive news for listed open positions.",
            },
        ),
        "requires_circuit_breaker": Noul(
            instructions="Is this an extreme systemic shock requiring emergency circuit breaker or stop tightening?",
            criteria={
                "true": "Severe systemic shock, surprise CB action, or flash dislocation needing immediate protection.",
                "false": "Normal scheduled volatility or non-systemic news.",
            },
        ),
        "should_tighten_stop": Noul(
            instructions="Should trailing stop-loss levels on exposed open positions be tightened proactively now?",
            criteria={
                "true": "Headline raises near-term reversal or volatility spike risk against exposed positions.",
                "false": "No immediate stop tightening required.",
            },
        ),
    }


build_news_realtime_questions = build_realtime_news_questions


def build_fundamental_verifier_questions() -> dict[str, Union[Noul, Score, Choice]]:
    """
    Evaluates internal logical consistency of macro fundamental brief.
    Replaces free-text contradiction strings with 4 atomic Noul contradiction types.
    """
    return {
        "internally_consistent": Noul(
            instructions="Is the macro narrative free of internal contradictions between stated currency biases and reasoning provided?",
            criteria={
                "true": "Narrative tone, currency biases, and risk sentiment all align logically",
                "false": "Contradiction found: e.g. hawkish narrative with bearish USD bias, or risk-on with bullish XAU without specific catalyst",
            },
        ),
        "contradiction_bias_vs_narrative": Noul(
            instructions="Does the narrative tone CONTRADICT any stated currency bias? E.g. hawkish Fed language but USD listed as bearish.",
            criteria={
                "true": "Clear contradiction between narrative direction and at least one currency bias",
                "false": "Narrative tone and currency biases are aligned",
            },
        ),
        "contradiction_risk_vs_bias": Noul(
            instructions="Does the risk_sentiment CONTRADICT the currency biases? E.g. risk-on sentiment but XAU (safe haven) listed bullish without idiosyncratic reason.",
            criteria={
                "true": "Risk sentiment contradicts expected asset class behavior based on biases",
                "false": "Risk sentiment and biases are consistent",
            },
        ),
        "contradiction_confidence_vs_uncertainty": Noul(
            instructions="Is confidence > 0.7 despite the narrative describing significant uncertainty, conflicting data, or heavy hedging?",
            criteria={
                "true": "High confidence stated but narrative reveals substantial uncertainty or caveats",
                "false": "Confidence level is proportionate to narrative certainty",
            },
        ),
        "contradiction_data_vs_conclusion": Noul(
            instructions="Do any specific data points cited in the narrative contradict the directional conclusion drawn from them?",
            criteria={
                "true": "Data points cited lead to a different conclusion than what the narrative claims",
                "false": "Data points and conclusions are logically aligned",
            },
        ),
        "unjustified_confidence": Noul(
            instructions="Is the overall confidence level unjustifiably high given the uncertainty or contradictions in the analysis?",
            criteria={
                "true": "Confidence > 0.7 despite significant hedging language, data gaps, or conflicting signals",
                "false": "Confidence level is proportionate to the strength of evidence presented",
            },
        ),
        "counter_thesis_is_substantive": Noul(
            instructions="Is the strongest_counter_thesis specific, falsifiable, and non-generic?",
            criteria={
                "true": "Counter thesis references specific data threshold or event (e.g. 'If NFP > 250k')",
                "false": "Counter thesis is vague/generic (e.g. 'markets can be unpredictable', 'risks exist')",
            },
        ),
        "verdict": Choice(
            instructions="What is the overall verification verdict for this fundamental brief?",
            criteria={
                "pass": "Analysis is internally consistent, confidence justified, counter thesis is substantive",
                "flag_for_review": "Minor inconsistencies or borderline confidence justification",
                "reject": "Major internal contradiction or unjustified high confidence",
            },
        ),
        "quality_score": Score(
            instructions="Rate the overall analytical rigor and internal coherence of this fundamental brief",
            criteria=[
                "Fundamentally flawed — major contradictions or baseless claims",
                "Acceptable but with notable gaps or minor inconsistencies",
                "Solid analysis with good internal coherence and evidence-backed claims",
                "Excellent — rigorous, consistent, with well-calibrated confidence and specific counter-thesis",
            ],
        ),
    }


def build_news_classification_verify_questions() -> dict[str, Union[Choice, Noul]]:
    """
    Sub-100ms verification and calibration for classified news items.
    Handles High/Medium boundary calibration and Breaking downgrade skeptical check.
    """
    return {
        "impact_correct": Noul(
            instructions="Is the assigned impact level (BREAKING/HIGH/MEDIUM/LOW/NONE) appropriate for this news item?",
            criteria={
                "true": "Impact level matches the actual market-moving potential of this news",
                "false": "Impact level is too high or too low for this news content",
            },
        ),
        "corrected_impact": Choice(
            instructions="What should the correct impact level be?",
            criteria={
                "BREAKING": "Immediate market-moving shock: unexpected central bank action, major geopolitical escalation, black swan",
                "HIGH": "Significant scheduled data beat/miss or policy shift: NFP surprise, rate decision contrary to consensus",
                "MEDIUM": "Notable but within expected range: in-line data, expected guidance, moderate revision",
                "LOW": "Minor commentary or routine update: no immediate market impact expected",
                "NONE": "Noise, opinion, stale rehash, or non-financial content",
            },
        ),
        "currencies_relevant": Noul(
            instructions="Are the tagged currency pairs actually affected by this news?",
            criteria={
                "true": "Tagged currencies/assets have direct causal exposure to this news.",
                "false": "Tagged currencies are wrong, missing key exposures, or irrelevant.",
            },
        ),
        "breaking_verdict": Choice(
            instructions="For items classified as BREAKING: should the classification be confirmed or downgraded?",
            criteria={
                "CONFIRM": "Genuinely BREAKING — unexpected, immediate market impact, not pre-scheduled",
                "DOWNGRADE_TO_HIGH": "Important but scheduled/expected — should be HIGH not BREAKING",
                "DOWNGRADE_TO_MEDIUM": "Not market-moving enough — should be MEDIUM at most",
            },
        ),
    }


def build_digest_consistency_questions() -> dict[str, Union[Noul, Score, Choice]]:
    """
    Gating questions for News Digest internal consistency.
    Determines whether expensive LLM reconciliation is needed.
    """
    return {
        "has_contradictions": Noul(
            instructions="Does the news digest contain any internal contradictions between different sections?",
            criteria={
                "true": "Two or more sections make conflicting claims about the same topic, asset, or event",
                "false": "Digest is internally consistent across all sections",
            },
        ),
        "contradiction_severity": Choice(
            instructions="If contradictions exist, what is their severity?",
            criteria={
                "none": "No contradictions detected",
                "minor": "Minor inconsistencies that don't affect trading decisions",
                "material": "Material contradictions that could mislead trading decisions",
            },
        ),
        "captures_key_events": Noul(
            instructions="Does the digest accurately capture the most market-moving events from the news batch?",
            criteria={
                "true": "All high-impact catalysts from the news batch are faithfully covered.",
                "false": "Omits or buries major market-moving events from the batch.",
            },
        ),
        "bias_balanced": Noul(
            instructions="Is the digest balanced, not overweighting minor news while underweighting major catalysts?",
            criteria={
                "true": "Proportional weighting of high-impact catalysts vs minor updates.",
                "false": "Distorted emphasis overweighting noise over major macro catalysts.",
            },
        ),
        "digest_quality": Score(
            instructions="Rate the overall quality and utility of this news digest for trading decisions",
            criteria=[
                "Poor — misses key events or misleading emphasis",
                "Adequate — covers main events but lacks nuance",
                "Good — accurate prioritization with actionable insights",
                "Excellent — precise, concise, and actionable",
            ],
        ),
    }


def build_position_guard_questions(symbol: str = "", direction: str = "") -> dict[str, Union[Noul, Score]]:
    """
    Real-time position threat assessment questions for PositionGuardian.
    """
    return {
        "adverse_momentum": Noul(
            instructions="Given the current market data and position details in state, is there strong adverse momentum against our open position?",
            criteria={
                "true": "Price moving sharply against position direction, volume increasing, key level broken",
                "false": "Normal fluctuation, consolidation, or favorable momentum",
            },
        ),
        "sl_threat_level": Score(
            instructions="How close is current price action to threatening the stop-loss of the open position?",
            criteria=[
                "Safe — price well within favorable zone",
                "Normal — standard volatility, no immediate concern",
                "Elevated — approaching danger zone, consider trailing stop",
                "Critical — stop-loss under immediate threat, consider defensive action",
            ],
        ),
        "should_tighten_stop": Noul(
            instructions="Based on current volatility and price structure, should the trailing stop for the position be tightened?",
            criteria={
                "true": "Adverse momentum or elevated volatility warrants tightening trailing stop.",
                "false": "Normal price breathing room; keep current stop distance.",
            },
        ),
    }


build_position_guardian_questions = build_position_guard_questions


def build_telegram_intent_questions() -> dict[str, Union[Choice, Noul]]:
    """
    Routes interactive Telegram/chat messages to intent domain, model tier, and capability flags.
    """
    return {
        "intent": Choice(
            instructions="Classify the trader's primary intent in this message.",
            criteria={
                "macro_outlook": "Overall market conditions, fundamental brief status/content, macro regime, central bank/Fed/NFP/CPI/DXY/VIX outlook",
                "news_verification": "Checking specific breaking news, geopolitical events, news digest, or verifying if a news item is already in the news database",
                "opportunity_analysis": "Asking for best trade opportunities, asset predictions, or technical/fundamental analysis of specific symbols (e.g. XAUUSD, EURUSD)",
                "portfolio_pnl": "Checking running/open positions, account balance, PnL (today/week/month), win rate, or listing past/losing trades",
                "loss_diagnostics": "Analyzing root causes of losing trades, why trades failed or were rejected, why bot did not open trades, or checking lessons/constraints",
                "trade_action": "Executing/closing/modifying trades, calculating lot size/SL/TP, setting price alerts, checking pending triggers, or saving market intelligence",
                "system_ops": "Checking bot health, server telemetry, API token usage/costs, logs, or schedules",
                "raw_database_sql": "Explicitly requesting raw SQL queries, inspecting database table schemas, or auditing raw database tables",
                "coding_workspace": "Software coding, codebase edits, Excel/Notion/Google Workspace/file operations, or desktop automation",
                "general_chat": "Simple greeting, thanks, or general conceptual trading education requiring no live data",
            },
        ),
        "model_tier": Choice(
            instructions="What reasoning depth does this message require?",
            criteria={
                "none": "Trivial greeting or direct 1-tool factual lookup (open positions, brief timestamp, balance)",
                "light": "Simple status check, quick lookup, or single-fact question",
                "medium": "Multi-tool synthesis, trade history summary, single-pair analysis, news verification, or alert/trade proposal",
                "heavy": "Deep multi-factor analysis, root-cause post-mortem of losing trades, NFP/FOMC scenario forecasting, or multi-pair comparison",
            },
        ),
        "is_urgent": Noul(
            instructions="Does this message convey urgency, panic, or time-sensitive execution?",
            criteria={
                "true": "Immediate execution, emergency stop/close, or urgent breaking event.",
                "false": "Routine query or non-urgent analysis.",
            },
        ),
        "requires_confirmation": Noul(
            instructions="Does this action require explicit confirmation before execution (e.g., trade execution, kill switch)?",
            criteria={
                "true": "Mutating broker order, kill switch, or config/risk limit change.",
                "false": "Read-only lookup, analysis, or explanation.",
            },
        ),
        "cap_fundamental_brief": Noul(
            instructions="Needs the latest Stage 1 fundamental brief, macro regime, overall market overview, or currency bias?",
            criteria={
                "true": "Asks for macro regime, Stage 1 brief, or currency bias overview.",
                "false": "Does not require Stage 1 fundamental brief.",
            },
        ),
        "cap_news_intel": Noul(
            instructions="Needs searching/reading recent news items, news digest, checking whether specific news is recorded, or saving market intelligence?",
            criteria={
                "true": "Asks about news headlines, digest, or saving market intelligence.",
                "false": "Does not require news database tools.",
            },
        ),
        "cap_calendar_macro_data": Noul(
            instructions="Needs economic calendar (NFP, CPI, FOMC), FedWatch probabilities, central bank expectations, DXY, Treasury yields, COT, or EIA oil data?",
            criteria={
                "true": "Asks for scheduled macro calendar, rates, yields, DXY, COT, or EIA data.",
                "false": "Does not require macro calendar/rates tools.",
            },
        ),
        "cap_technical_opportunity": Noul(
            instructions="Needs asset analysis, best trade opportunities/scans, price charts, SMC zones, technical indicators, or multi-pair comparison?",
            criteria={
                "true": "Asks for pair analysis, setups, charts, SMC zones, or indicators.",
                "false": "Does not require technical analysis tools.",
            },
        ),
        "cap_portfolio_trades": Noul(
            instructions="Needs open/running positions, PnL summary (daily/weekly/monthly), trade history list, paper trading performance, or active triggers/pending orders?",
            criteria={
                "true": "Asks for open positions, PnL, trade history, or pending orders.",
                "false": "Does not require portfolio/trade ledger tools.",
            },
        ),
        "cap_diagnostics_memory": Noul(
            instructions="Needs root-cause autopsy of losing trades, trade details, historical memories/reflections, negative constraints, rejection history, risk verdicts, or recent activity?",
            criteria={
                "true": "Asks for trade autopsy, reflections, rejection logs, or agent memory.",
                "false": "Does not require diagnostics/memory tools.",
            },
        ),
        "cap_risk_sizing_action": Noul(
            instructions="Needs risk state/drawdown limits, account info, lot/SL/TP sizing, closing/modifying trades, or setting a price alert?",
            criteria={
                "true": "Asks for drawdown/risk limits, lot sizing, alerts, or trade modification.",
                "false": "Does not require risk/sizing action tools.",
            },
        ),
        "cap_sentiment_volatility": Noul(
            instructions="Needs VIX, Fear & Greed index, retail/FXSSI sentiment, funding rates, or risk-on/risk-off gauge?",
            criteria={
                "true": "Asks for VIX, Fear & Greed, retail sentiment, or funding rates.",
                "false": "Does not require sentiment/volatility tools.",
            },
        ),
        "cap_system_ops": Noul(
            instructions="Needs system health, API token usage/costs, server telemetry, or system logs?",
            criteria={
                "true": "Asks for health diagnostics, token usage, costs, or system logs.",
                "false": "Does not require system ops telemetry.",
            },
        ),
        "cap_raw_sql_admin": Noul(
            instructions="User EXPLICITLY requests executing raw SQL or inspecting database table schemas (NOT casually saying 'update' or 'database berita')?",
            criteria={
                "true": "Explicit request for raw SQL queries, SQL SELECT, table counts, or DB schema inspection.",
                "false": "Normal market/brief/news/trade question answered by domain tools (even if saying 'update' or 'database').",
            },
        ),
        "cap_quant_stats": Noul(
            instructions="Needs win rate, profit factor, analytical breakdown per pair, signal performance, edge/calibration status, or strategy backtest?",
            criteria={
                "true": "Asks for win rate, profit factor, calibration, or strategy backtest stats.",
                "false": "Does not require quantitative performance stats.",
            },
        ),
    }
