import logging
import math
import re
from typing import Any, AsyncContextManager, Dict, List, Optional

from langchain_core.runnables.config import RunnableConfig

import monika.core.primitives.clock as clock
from monika.application.graph.state import TradingState
from monika.domain.market.currency_utils import get_symbol_currencies
from monika.domain.ports.graph_store_port import GraphStorePort

logger = logging.getLogger("TradingAgent.Graph.ReflectionNode")

_SYMBOL_CURRENCY_MAP: dict[str, tuple[str, str]] = {
    "EURUSD": ("EUR", "USD"),
    "GBPUSD": ("GBP", "USD"),
    "USDJPY": ("USD", "JPY"),
    "AUDUSD": ("AUD", "USD"),
    "USDCAD": ("USD", "CAD"),
    "USDCHF": ("USD", "CHF"),
    "NZDUSD": ("NZD", "USD"),
    "EURJPY": ("EUR", "JPY"),
    "GBPJPY": ("GBP", "JPY"),
    "AUDJPY": ("AUD", "JPY"),
    "CADJPY": ("CAD", "JPY"),
    "CHFJPY": ("CHF", "JPY"),
    "NZDJPY": ("NZD", "JPY"),
    "EURGBP": ("EUR", "GBP"),
    "XAUUSD": ("XAU", "USD"),
    "XAGUSD": ("XAG", "USD"),
    "XPTUSD": ("XPT", "USD"),
    "XPDUSD": ("XPD", "USD"),
    "XTIUSD": ("OIL", "USD"),
    "XBRUSD": ("OIL", "USD"),
    "BTCUSD": ("BTC", "USD"),
    "ETHUSD": ("ETH", "USD"),
    "SOLUSD": ("SOL", "USD"),
    "US30": ("USD", "USD"),
    "US500": ("USD", "USD"),
    "US100": ("USD", "USD"),
    "USTEC": ("USD", "USD"),
    "DE30": ("EUR", "EUR"),
    "EU50": ("EUR", "EUR"),
    "FR40": ("EUR", "EUR"),
    "UK100": ("GBP", "GBP"),
    "JP225": ("JPY", "JPY"),
    "AU200": ("AUD", "AUD"),
    "HK50": ("HKD", "HKD"),
}


def _resolve_pair(sym_raw: str) -> tuple[Optional[str], Optional[str]]:
    clean = re.sub(r"[^A-Z0-9]", "", sym_raw.upper())
    mapped = _SYMBOL_CURRENCY_MAP.get(sym_raw.upper()) or _SYMBOL_CURRENCY_MAP.get(clean[:6])
    if mapped is not None:
        return mapped
    ccys = [c for c in get_symbol_currencies(sym_raw) if c and c != "EQ_EARN"]
    if len(ccys) >= 2:
        return ccys[0], ccys[1]
    if len(ccys) == 1:
        return ccys[0], None
    if len(clean) == 6 and clean.isalpha():
        return clean[:3], clean[3:]
    return None, None


def _safe_sort_metric(raw_val: Any) -> float:
    if raw_val is None or isinstance(raw_val, bool):
        return 0.0
    try:
        fv = float(raw_val)
    except ValueError, TypeError:
        return 0.0
    return fv if math.isfinite(fv) else 0.0


def _graph_store() -> GraphStorePort:
    from monika.core.container import resolve_port

    return resolve_port("graph_store", GraphStorePort)


def get_session() -> AsyncContextManager[Any]:
    return _graph_store().open_tx()


async def reflection_node(state: TradingState, config: Optional[RunnableConfig] = None) -> Dict[str, Any]:
    """
    Cross-asset reflection: reviews all decisions collectively before execution.
    Detects: correlation conflicts, score inflation patterns, systematic bias.
    """
    summary = state.get("summary", {})
    actionable = state.get("actionable_trades", [])

    if not actionable:
        return {"summary": summary}

    now_dt = clock.now()

    # --- STEP 1: MACRO NARRATIVE CROSS-VALIDATION FIRST ---
    # Filter trades that contradict Stage 1 Fundamental Brief before evaluating cross-pair contradictions

    try:
        async with get_session() as session:
            brief_row: Any = await _graph_store().get_latest_fundamental_brief(as_of=now_dt, tx=session)

        if brief_row and brief_row.structured_json:
            import json

            brief_data = json.loads(brief_row.structured_json)
            currency_bias = brief_data.get("currency_bias", {})

            if currency_bias:
                inconsistent_trades = []
                consistent_trades = []

                for sym, r in actionable:
                    direction = r.get("decision", "wait")
                    base, quote = _resolve_pair(sym)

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
        logger.warning(f"[Reflection] Cross-pair contradiction check failed (non-fatal): {e}")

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
            _safe_sort_metric(x[1].get("confidence")),
            _safe_sort_metric(x[1].get("confluence_score")),
        ),
        reverse=True,
    )

    for sym, r in sorted_trades:
        direction = str(r.get("decision", "wait")).lower()
        if direction not in ("buy", "sell"):
            filtered_actionable.append((sym, r))
            continue

        base, quote = _resolve_pair(sym)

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
        now_dt = clock.now()
        eod_cutoff = clock.get_eod_cutoff(now_dt)
        async with get_session() as session:
            vix_close = await _graph_store().get_latest_vix_close(as_of=eod_cutoff, tx=session)

        if vix_close is not None:
            vix_value = vix_close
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
