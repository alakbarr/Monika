"""
Confluence Verifier — Deterministik layer untuk memvalidasi AI confluence score.
Checks factual conditions independently dari model's judgment.
"""

import json
import logging
from datetime import datetime, timedelta, timezone

from sqlalchemy.ext.asyncio import AsyncSession

import monika.core.primitives.clock as clock
from monika.application.analysis.calculators.confluence_calculator import calculate_confluence
from monika.infrastructure.database.models import AssetAnalysis

logger = logging.getLogger("TradingAgent.ConfluenceVerifier")


async def verify_confluence(session: AsyncSession, analysis: AssetAnalysis, settings: dict) -> dict:
    """
    Verifikasi deterministik apakah AI confluence claim masuk akal.
    Return: {verified: bool, computed_score: int, discrepancy: int, blocking_issues: list}
    """
    symbol = analysis.symbol
    direction = analysis.decision
    entry_zone = {}
    if analysis.entry_zone:
        try:
            entry_zone = json.loads(analysis.entry_zone)
        except Exception:
            pass

    entry_price = entry_zone.get("price") or analysis.price_at_analysis
    sl = analysis.stop_loss
    tp = analysis.take_profit

    raw_factors = getattr(analysis, "confluence_factors_json", None) or getattr(analysis, "confluence_factors", None)
    factors = []
    if raw_factors:
        try:
            factors = json.loads(raw_factors) if isinstance(raw_factors, str) else list(raw_factors)
        except Exception:
            factors = []

    spec_biases = None
    raw_spec = getattr(analysis, "specialist_biases_json", None) or getattr(analysis, "specialist_biases", None)
    if raw_spec:
        try:
            spec_biases = json.loads(raw_spec) if isinstance(raw_spec, str) else dict(raw_spec)
        except Exception:
            spec_biases = None

    as_of = getattr(analysis, "generated_at", None) or getattr(analysis, "created_at", None) or clock.now()

    calc_res = await calculate_confluence(
        session,
        symbol,
        direction,
        entry_price,
        sl,
        tp,
        settings=settings,
        confluence_factors=factors,
        specialist_biases=spec_biases,
        as_of=as_of,
    )
    computed_score = calc_res.get("computed_score", 0)
    blocking_issues = calc_res.get("blocking_issues", [])

    # ===== CHECK 6: AI score vs computed score discrepancy =====
    ai_score = analysis.confluence_score or 0
    discrepancy = ai_score - computed_score

    # Check symbol-specific discrepancy allowed, fallback to general setting
    risk_cfg = settings.get("trading", {}).get("risk", {})
    default_allowed = (
        5 if symbol in {"BTCUSD", "XTIUSD", "XBRUSD", "XAUUSD"} else risk_cfg.get("max_score_discrepancy_allowed", 4)
    )
    max_allowed_discrepancy = risk_cfg.get("max_score_discrepancy_by_symbol", {}).get(symbol, default_allowed)
    if discrepancy > max_allowed_discrepancy:
        from monika.core.config.risk_defaults import DEFAULT_MAX_CONFLUENCE_SCORE

        blocking_issues.append(
            f"Score inflation suspected: AI reported {ai_score}/{DEFAULT_MAX_CONFLUENCE_SCORE} "
            f"but factual checks computed {computed_score}. "
            f"Discrepancy of {discrepancy} exceeds tolerance of {max_allowed_discrepancy}."
        )

    verified = len(blocking_issues) == 0

    return {
        "verified": verified,
        "computed_score": computed_score,
        "ai_score": ai_score,
        "claude_score": ai_score,
        "discrepancy": discrepancy,
        "blocking_issues": blocking_issues,
        "symbol": symbol,
        "direction": direction,
    }
