import json
import logging
from typing import Any, Dict, List, Optional

from langchain_core.runnables.config import RunnableConfig

import monika.core.primitives.clock as clock
from monika.application.graph.state import TradingState

logger = logging.getLogger("TradingAgent.Graph.ReflectionNode")


async def reflection_node(state: TradingState, config: Optional[RunnableConfig] = None) -> Dict[str, Any]:
    """
    Cross-asset reflection: reviews all decisions collectively before execution.
    Detects: correlation conflicts, score inflation patterns, systematic bias.
    """
    configurable = (
        config.get("configurable") if isinstance(config, dict) else getattr(config, "configurable", None)
    ) or {}
    scheduler = configurable.get("scheduler") if isinstance(configurable, dict) else None
    summary = state.get("summary", {})
    actionable = state.get("actionable_trades", [])

    if not actionable:
        return {"summary": summary}

    now_dt = clock.now()

    # --- STEP 1: MACRO NARRATIVE CROSS-VALIDATION FIRST ---
    # Filter trades that contradict Stage 1 Fundamental Brief before evaluating cross-pair contradictions
    SYMBOL_CURRENCY_MAP = {
        "EURUSD": ("EUR", "USD"),
        "GBPUSD": ("GBP", "USD"),
        "USDJPY": ("USD", "JPY"),
        "AUDUSD": ("AUD", "USD"),
        "USDCAD": ("USD", "CAD"),
        "USDCHF": ("USD", "CHF"),
        "NZDUSD": ("NZD", "USD"),
        "EURJPY": ("EUR", "JPY"),
        "GBPJPY": ("GBP", "JPY"),
        "EURGBP": ("EUR", "GBP"),
        "XAUUSD": ("XAU", "USD"),
        "XTIUSD": ("OIL", "USD"),
        "XBRUSD": ("OIL", "USD"),
        "BTCUSD": ("BTC", "USD"),
        "ETHUSD": ("ETH", "USD"),
    }
    try:
        from sqlalchemy import select

        from monika.infrastructure.database.db import get_session
        from monika.infrastructure.database.models import FundamentalBrief

        async with get_session() as session:
            brief_row = (
                await session.execute(
                    select(FundamentalBrief)
                    .where(FundamentalBrief.generated_at <= now_dt)
                    .order_by(FundamentalBrief.generated_at.desc())
                    .limit(1)
                )
            ).scalar_one_or_none()

        if brief_row and brief_row.structured_json:
            import json

            brief_data = json.loads(brief_row.structured_json)
            currency_bias = brief_data.get("currency_bias", {})

            if currency_bias:
                inconsistent_trades = []
                consistent_trades = []

                for sym, r in actionable:
                    direction = r.get("decision", "wait")
                    import re

                    clean_sym = re.sub(r"[^A-Z]", "", sym.upper())[:6]
                    base, quote = SYMBOL_CURRENCY_MAP.get(sym, SYMBOL_CURRENCY_MAP.get(clean_sym, (None, None)))
                    if base is None and len(clean_sym) == 6:
                        base, quote = clean_sym[:3], clean_sym[3:]

                    if base is None or quote is None:
                        consistent_trades.append((sym, r))
                        continue

                    from monika.domain.market.bias_utils import normalize_bias

                    base_bias = normalize_bias(currency_bias.get(base, "neutral"))
                    quote_bias = normalize_bias(currency_bias.get(quote, "neutral"))

                    if direction == "buy":
                        is_consistent = base_bias == "bullish" or quote_bias == "bearish"
                        is_consistent = is_consistent or (base_bias == "neutral" and quote_bias == "neutral")
                    elif direction == "sell":
                        is_consistent = base_bias == "bearish" or quote_bias == "bullish"
                        is_consistent = is_consistent or (base_bias == "neutral" and quote_bias == "neutral")
                    else:
                        is_consistent = True

                    if not is_consistent:
                        logger.warning(
                            f"[Reflection] MACRO INCONSISTENCY: {sym} {direction.upper()} "
                            f"contradicts brief bias ({base}={base_bias}, {quote}={quote_bias}). "
                            f"Filtering macro-inconsistent trade first."
                        )
                        r_copy = dict(r)
                        r_copy["macro_inconsistent"] = True
                        r_copy["macro_inconsistency_detail"] = (
                            f"{sym} {direction.upper()} contradicts brief: {base}={base_bias}, {quote}={quote_bias}"
                        )
                        inconsistent_trades.append((sym, r_copy))
                    else:
                        consistent_trades.append((sym, r))

                if inconsistent_trades and consistent_trades:
                    logger.warning(
                        f"[Reflection] Filtering {len(inconsistent_trades)} macro-inconsistent trades in favor of {len(consistent_trades)} consistent ones."
                    )
                    summary["reflection_macro_inconsistent_filtered"] = [
                        f"{sym} {r.get('decision', '?').upper()}" for sym, r in inconsistent_trades
                    ]
                    actionable = consistent_trades
                elif inconsistent_trades and not consistent_trades:
                    logger.warning(
                        "[Reflection] ALL actionable trades are macro-inconsistent. Proceeding but flagging all."
                    )
                    summary["reflection_all_macro_inconsistent"] = True
                    actionable = inconsistent_trades
    except Exception as e:
        logger.warning(f"[Reflection] Macro consistency check failed (non-fatal): {e}")

    # === STEP 2: Correlation conflict detection ===
    try:
        from monika.application.protocol.context_coherence import compute_cross_pair_contradictions

        analyses_dict = dict(actionable)
        contradictions = compute_cross_pair_contradictions(analyses_dict)
        for c in contradictions:
            logger.warning(f"[Reflection] Cross-pair contradictions detected: {c['description']}")
            recommended = c.get("recommended_filter")
            if recommended in ("USD_STRONG", "KEEP_STRONG_USD"):
                kept_symbols = set(c.get("strong_usd_symbols", []))
                actionable = [
                    (sym, r) for sym, r in actionable if sym in kept_symbols or sym not in c.get("weak_usd_symbols", [])
                ]
            elif recommended in ("USD_WEAK", "KEEP_WEAK_USD"):
                kept_symbols = set(c.get("weak_usd_symbols", []))
                actionable = [
                    (sym, r)
                    for sym, r in actionable
                    if sym in kept_symbols or sym not in c.get("strong_usd_symbols", [])
                ]
            summary["reflection_contradiction_filtered"] = c["description"]
    except Exception as e:
        logger.debug(f"[Reflection] Cross-pair contradiction check failed: {e}")

    # Dynamic net currency exposure decomposition across all major currencies
    # Base currency gets +1 for BUY, -1 for SELL
    # Quote currency gets -1 for BUY, +1 for SELL
    # Limits net directional concentration per currency to <= 2
    filtered_actionable = []
    running_exposure: Dict[str, int] = {}
    throttled_trades: List[str] = []

    # Sort actionable trades by confidence descending, so highest-conviction trades claim exposure first
    sorted_trades = sorted(
        actionable,
        key=lambda x: (
            float(x[1].get("confidence", 0.0) or 0.0),
            float(x[1].get("confluence_score", 0.0) or 0.0),
        ),
        reverse=True,
    )

    for sym, r in sorted_trades:
        direction = str(r.get("decision", "wait")).lower()
        if direction not in ("buy", "sell"):
            filtered_actionable.append((sym, r))
            continue

        import re

        clean_sym = re.sub(r"[^A-Z]", "", sym.upper())[:6]
        base, quote = SYMBOL_CURRENCY_MAP.get(sym, SYMBOL_CURRENCY_MAP.get(clean_sym, (None, None)))
        if base is None and len(clean_sym) == 6:
            base, quote = clean_sym[:3], clean_sym[3:]

        if not base or not quote:
            filtered_actionable.append((sym, r))
            continue

        base_delta = 1 if direction == "buy" else -1
        quote_delta = -1 if direction == "buy" else 1

        new_base_exp = running_exposure.get(base, 0) + base_delta
        new_quote_exp = running_exposure.get(quote, 0) + quote_delta

        if abs(new_base_exp) > 2 or abs(new_quote_exp) > 2:
            offending_ccy = base if abs(new_base_exp) > 2 else quote
            curr_exp = running_exposure.get(offending_ccy, 0)
            logger.warning(
                f"[Reflection] Throttling {sym} {direction.upper()}: net currency exposure on {offending_ccy} "
                f"would exceed maximum limit of 2 (current={curr_exp}, new={curr_exp + (base_delta if offending_ccy == base else quote_delta)}). "
                f"Filtering to prevent correlated currency concentration."
            )
            throttled_trades.append(f"{sym}_{direction}")
            continue

        running_exposure[base] = new_base_exp
        running_exposure[quote] = new_quote_exp
        filtered_actionable.append((sym, r))

    if throttled_trades:
        summary["reflection_filtered"] = (
            f"Throttled {len(throttled_trades)} trades exceeding net currency limit: {', '.join(throttled_trades)}"
        )
        actionable = filtered_actionable

    # === CHECK 2: Score inflation pattern detection ===
    confluence_scores = [r.get("confluence_score") for _, r in actionable if r.get("confluence_score") is not None]

    if len(confluence_scores) >= 2:
        avg_score = sum(confluence_scores) / len(confluence_scores)
        if avg_score >= 10.5:  # All assets reporting very high scores simultaneously is suspicious
            logger.warning(
                f"[Reflection] Potential score inflation: avg confluence = {avg_score:.1f} "
                f"across {len(confluence_scores)} assets. Adding +1 to effective threshold."
            )
            # Mark for execution node to apply stricter check
            summary["reflection_score_inflation_suspected"] = True

    # === CHECK 3: VIX-adjusted filtering ===
    # Defensive default: Assume elevated volatility (VIX=25) when data is unavailable,
    # constraining trade concurrency to 1 trade under fail-safe posture.
    vix_value = None
    try:
        from sqlalchemy import select

        from monika.infrastructure.database.db import get_session
        from monika.infrastructure.database.models import VIXData

        now_dt = clock.now()
        eod_cutoff = clock.get_eod_cutoff(now_dt)
        async with get_session() as session:
            vix_row = (
                await session.execute(
                    select(VIXData).where(VIXData.date <= eod_cutoff).order_by(VIXData.date.desc()).limit(1)
                )
            ).scalar_one_or_none()

        if vix_row and vix_row.close is not None:
            vix_value = vix_row.close
        else:
            # VIX data tidak ada di DB — gunakan defensive default (25.0)
            vix_value = 25.0
            logger.warning("[Reflection] VIX data not found in DB. Applying defensive default VIX=25.0")
    except Exception as e:
        # Query gagal — gunakan defensive default (25.0)
        vix_value = 25.0
        logger.warning(f"[Reflection] VIX query failed ({e}). Applying defensive default VIX=25.0")

    if vix_value >= 38.0:
        # Extreme VIX: only keep highest confidence trade
        if len(actionable) > 1:
            actionable = sorted(actionable, key=lambda x: x[1].get("confidence", 0), reverse=True)[:1]
            summary["reflection_vix_filtered"] = f"VIX={vix_value:.1f} >= 38: limited to 1 trade"
            logger.info(
                f"[Reflection] VIX={vix_value:.1f}: filtered to 1 highest-confidence trade (extreme volatility)"
            )
    elif vix_value >= 25.0:
        # Elevated VIX: keep top 2 highest confidence trades
        if len(actionable) > 2:
            actionable = sorted(actionable, key=lambda x: x[1].get("confidence", 0), reverse=True)[:2]
            summary["reflection_vix_filtered"] = f"VIX={vix_value:.1f} >= 25: limited to top 2 trades"
            logger.info(f"[Reflection] VIX={vix_value:.1f}: filtered to top 2 trades (elevated volatility)")

    # Sinkronkan asset_analyses agar trade yang difilter reflection berstatus "wait" (copy-on-write immutability)
    actionable_syms = {s for s, _ in actionable}
    raw_analyses = state.get("asset_analyses", {})
    updated_analyses: Dict[str, Any] = {}
    if isinstance(raw_analyses, dict):
        for sym, a_dict in raw_analyses.items():
            if isinstance(a_dict, dict):
                a_copy = dict(a_dict)
                if sym not in actionable_syms and str(a_copy.get("decision", "")).lower() in ("buy", "sell"):
                    logger.info(
                        f"[Reflection] Marking filtered asset {sym} as decision='wait' in state['asset_analyses']"
                    )
                    a_copy["decision"] = "wait"
                    a_copy["reflection_filtered"] = True
                updated_analyses[sym] = a_copy
            else:
                updated_analyses[sym] = a_dict
    else:
        updated_analyses = raw_analyses

    logger.info(f"[Reflection] Final actionable after reflection: {[s for s, _ in actionable]}")
    return {
        "summary": summary,
        "actionable_trades": actionable,
        "asset_analyses": updated_analyses,
        "reflection_applied": True,
    }
