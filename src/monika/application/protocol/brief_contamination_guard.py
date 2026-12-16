"""
Brief Contamination Guard
Validates Stage 1 brief integrity before allowing Stage 2 propagation.
Implements anti-contamination measures per SSVP research (`F6-CRIT-30`).
"""

from __future__ import annotations

import logging
from datetime import datetime, timedelta, timezone
from typing import Any, Optional

from monika.application.bootstrap import resolve_port
from monika.core.primitives import clock
from monika.core.serialization import coerce_str_dict, finite_float_or_none, safe_json_loads
from monika.domain.market.bias_utils import normalize_bias
from monika.domain.ports.protocol_store_port import BatchedTemporalTimestamps, ProtocolStorePort

logger = logging.getLogger("TradingAgent.BriefContaminationGuard")


def func_abs(x: Any) -> Any:
    return abs(x) if isinstance(x, (int, float)) else x


class BriefContaminationGuard:
    """Protects against contamination spreading from Stage 1 to all Stage 2 agents."""

    INTERNALLY_CONSISTENT_GROUPS = {
        "usd_long_pairs": ["EURUSD", "GBPUSD", "AUDUSD"],
        "usd_short_pairs": ["USDJPY"],
        "safe_haven": ["XAUUSD"],
    }

    @staticmethod
    async def _query_sticky_currencies(
        session: Any,
        min_consecutive_cycles: int = 4,
        cycle_gap_seconds: int = 1800,
        lookback_days: int = 7,
        limit: int = 20,
        *,
        store: Optional[ProtocolStorePort] = None,
    ) -> tuple[dict[str, str], Optional[str]]:
        """Return `(sticky_map, error_message)` failing closed with error_message on DB failure."""
        try:
            cutoff = clock.now() - timedelta(days=lookback_days)
            repo = resolve_port("protocol_store", ProtocolStorePort, store)
            raw_briefs = await repo.list_recent_briefs_since(cutoff=cutoff, limit=limit, tx=session)

            distinct_cycle_briefs = []
            last_time: Optional[datetime] = None
            for b in raw_briefs:
                if b.generated_at:
                    if last_time is None or (last_time - b.generated_at).total_seconds() > cycle_gap_seconds:
                        distinct_cycle_briefs.append(b)
                        last_time = b.generated_at
                if len(distinct_cycle_briefs) == min_consecutive_cycles:
                    break

            if len(distinct_cycle_briefs) < min_consecutive_cycles:
                return {}, None

            parsed_biases: list[dict[str, Any]] = []
            for rb in distinct_cycle_briefs:
                if isinstance(rb.currency_bias, dict) and rb.currency_bias:
                    parsed_biases.append(dict(rb.currency_bias))
                elif rb.structured_json:
                    b_data = safe_json_loads(rb.structured_json, None, expected_type=dict)
                    if b_data is not None:
                        parsed_biases.append(coerce_str_dict(b_data.get("currency_bias")))

            if len(parsed_biases) < min_consecutive_cycles:
                return {}, None

            last_n_biases = parsed_biases[:min_consecutive_cycles]
            sticky_currencies: dict[str, str] = {}
            all_currencies: set[str] = set().union(*[pb.keys() for pb in last_n_biases])
            for cur in all_currencies:
                cur_biases = [pb.get(cur) for pb in last_n_biases if cur in pb]
                if len(cur_biases) == min_consecutive_cycles and all(
                    b == cur_biases[0] and b != "neutral" for b in cur_biases
                ):
                    sticky_currencies[cur] = str(cur_biases[0])

            return sticky_currencies, None
        except Exception as e:
            logger.warning("Error computing sticky currencies: %s", e)
            return {}, str(e)

    @staticmethod
    async def get_sticky_currencies(
        session: Any,
        min_consecutive_cycles: int = 4,
        cycle_gap_seconds: int = 1800,
        lookback_days: int = 7,
        limit: int = 20,
        *,
        store: Optional[ProtocolStorePort] = None,
    ) -> dict[str, str]:
        """Detect currencies whose non-neutral directional bias persisted across consecutive cycles."""
        sticky_currencies, _ = await BriefContaminationGuard._query_sticky_currencies(
            session,
            min_consecutive_cycles=min_consecutive_cycles,
            cycle_gap_seconds=cycle_gap_seconds,
            lookback_days=lookback_days,
            limit=limit,
            store=store,
        )
        return sticky_currencies

    @staticmethod
    async def validate_brief_integrity(
        session: Any,
        brief_data: dict[str, Any],
        settings: Optional[dict[str, Any]] = None,
        *,
        store: Optional[ProtocolStorePort] = None,
    ) -> tuple[bool, list[str], float]:
        """Multi-layer validation of Stage 1 brief. Returns `(is_safe, issues_list, contamination_risk_score)`."""
        if not isinstance(brief_data, dict):
            return False, ["Invalid non-dict brief structured payload"], 1.0
        issues: list[str] = []
        risk_score = 0.0
        repo = resolve_port("protocol_store", ProtocolStorePort, store)

        currency_bias = coerce_str_dict(brief_data.get("currency_bias"))
        risk_sentiment = brief_data.get("risk_sentiment") or "mixed"
        conf_val = finite_float_or_none(brief_data.get("confidence"))
        confidence = conf_val if conf_val is not None else 0.5

        usd_bias = normalize_bias(currency_bias.get("USD", "neutral"))
        eur_bias = normalize_bias(currency_bias.get("EUR", "neutral"))
        narrative_l = (brief_data.get("macro_narrative") or "").lower()
        has_divergence_justification = any(
            w in narrative_l
            for w in (
                "divergence",
                "rate spread",
                "yield spread",
                "fiscal",
                "ecb vs fed",
                "fed vs ecb",
                "boj",
                "shunto",
                "safe haven",
                "safe-haven",
                "liquidity",
                "energy crisis",
                "decoupling",
                "stagflation",
                "resilience",
                "exceptionalism",
                "tariff",
            )
        )

        if (usd_bias == "bullish" and eur_bias == "bullish") or (usd_bias == "bearish" and eur_bias == "bearish"):
            penalty = 0.15 if has_divergence_justification else 0.40
            issues.append(
                f"CORRELATION CONFLICT: Both USD and EUR labeled '{usd_bias}'. "
                f"{'Idiosyncratic divergence justified in narrative.' if has_divergence_justification else 'EURUSD correlation ~0.95 inverse makes this rare without strong idiosyncratic drivers.'}"
            )
            risk_score += penalty

        gbp_bias = normalize_bias(currency_bias.get("GBP", "neutral"))
        aud_bias = normalize_bias(currency_bias.get("AUD", "neutral"))
        jpy_bias = normalize_bias(currency_bias.get("JPY", "neutral"))

        if (usd_bias == "bullish" and gbp_bias == "bullish") or (usd_bias == "bearish" and gbp_bias == "bearish"):
            penalty = 0.10 if has_divergence_justification else 0.30
            issues.append(
                f"CORRELATION CONFLICT: Both USD and GBP labeled '{usd_bias}' (GBPUSD/EURUSD high correlation)."
            )
            risk_score += penalty

        if (usd_bias == "bullish" and aud_bias == "bullish") or (usd_bias == "bearish" and aud_bias == "bearish"):
            penalty = 0.10 if has_divergence_justification else 0.25
            issues.append(
                f"CORRELATION CONFLICT: Both USD and AUD labeled '{usd_bias}' — AUDUSD historically moves inverse to USD strength."
            )
            risk_score += penalty

        has_safe_haven_driver = any(
            w in narrative_l
            for w in (
                "boj",
                "intervention",
                "gold",
                "xau",
                "geopolit",
                "central bank",
                "de-dollar",
                "safe haven",
                "inflation hedge",
                "war",
                "middle east",
            )
        )

        if risk_sentiment == "risk-on" and jpy_bias == "bullish":
            penalty = 0.05 if has_safe_haven_driver else 0.20
            issues.append(
                "SENTIMENT MISMATCH: risk_sentiment='risk-on' but JPY='bullish'. Requires idiosyncratic justification (e.g. BOJ policy shift)."
            )
            risk_score += penalty
        if risk_sentiment == "risk-off" and jpy_bias == "bearish":
            has_jpy_divergence_driver = any(
                w in narrative_l
                for w in (
                    "boj",
                    "carry",
                    "yield spread",
                    "rate spread",
                    "yield differential",
                    "rate differential",
                    "rate advantage",
                    "policy divergence",
                    "monetary divergence",
                    "divergence",
                    "intervention",
                )
            ) or bool(
                any(
                    any(w in str(c).lower() for w in ("boj", "carry", "yield spread", "rate spread", "divergence"))
                    for c in (brief_data.get("macro_catalysts") or [])
                )
            )
            if not has_jpy_divergence_driver:
                issues.append(
                    "SENTIMENT MISMATCH: risk_sentiment='risk-off' but JPY='bearish'. "
                    "JPY typically strengthens as a safe-haven during risk-off flows unless carry/yield divergence dominates."
                )
                risk_score += 0.20
            else:
                logger.debug(
                    "BriefContaminationGuard: JPY bearish during risk-off justified by policy/yield divergence."
                )

        xau_bias = normalize_bias(currency_bias.get("XAU", "neutral"))
        if risk_sentiment == "risk-on" and xau_bias == "bullish":
            penalty = 0.05 if has_safe_haven_driver else 0.20
            issues.append(
                "SENTIMENT MISMATCH: risk_sentiment='risk-on' but XAU='bullish'. "
                f"{'Gold idiosyncratic catalyst noted.' if has_safe_haven_driver else 'Gold is typically bearish in risk-on environments.'}"
            )
            risk_score += penalty

        # Check 3: Cross-validate with DXY (fail-closed penalty on query error)
        try:
            eod_cutoff = clock.get_eod_cutoff(clock.now())
            dxy_closes = await repo.list_recent_dxy_closes(eod_cutoff=eod_cutoff, limit=5, tx=session)

            if len(dxy_closes) >= 3:
                dxy_diff = dxy_closes[0] - dxy_closes[-1]
                dxy_pct = (dxy_diff / dxy_closes[-1] * 100.0) if dxy_closes[-1] > 0 else 0.0
                dxy_trend = "strengthening" if dxy_pct > 0.20 else ("weakening" if dxy_pct < -0.20 else "neutral")
                dxy_1d_up = (dxy_closes[0] - dxy_closes[1]) > 0

                has_reversal_catalyst = any(
                    w in narrative_l
                    for w in (
                        "reversal",
                        "catalyst",
                        "pivot",
                        "fed cut",
                        "hike",
                        "cpi miss",
                        "cpi beat",
                        "nfp",
                        "yield drop",
                        "yield spike",
                    )
                ) or bool(brief_data.get("macro_catalysts"))

                penalty = 0.15 if has_reversal_catalyst else 0.25
                if dxy_trend == "strengthening" and usd_bias == "bearish":
                    if not (not dxy_1d_up and has_reversal_catalyst):
                        issues.append(
                            f"DXY CONFLICT: DXY 5-day trend='{dxy_trend}' but brief says USD='{usd_bias}'. "
                            f"DXY is price-based. {'Reversal catalyst noted in brief.' if has_reversal_catalyst else 'Verify USD thesis against fresh macro releases.'}"
                        )
                        risk_score += penalty
                elif dxy_trend == "weakening" and usd_bias == "bullish":
                    if not (dxy_1d_up and has_reversal_catalyst):
                        issues.append(
                            f"DXY CONFLICT: DXY 5-day trend='{dxy_trend}' but brief says USD='{usd_bias}'. "
                            f"DXY is price-based. {'Reversal catalyst noted in brief.' if has_reversal_catalyst else 'Verify USD thesis against fresh macro releases.'}"
                        )
                        risk_score += penalty
        except Exception as e:
            logger.warning("BriefContaminationGuard: DXY check failed (fail-closed penalty): %s", e)
            issues.append(f"DXY check unavailable: {e}")
            risk_score += 0.25

        # Check 4: VIX consistency (fail-closed penalty on query error)
        try:
            eod_cutoff = clock.get_eod_cutoff(clock.now())
            vix_sample = await repo.get_latest_vix_sample(eod_cutoff=eod_cutoff, tx=session)

            if vix_sample is not None:
                vix_close = vix_sample[0]
                if vix_close > 30 and risk_sentiment == "risk-on":
                    issues.append(
                        f"VIX CONFLICT: VIX={vix_close:.1f} indicates HIGH FEAR "
                        f"but brief says risk_sentiment='{risk_sentiment}'. "
                        f"VIX is real-time market fear gauge — trust VIX over brief."
                    )
                    risk_score += 0.30
                elif vix_close < 13 and risk_sentiment == "risk-off":
                    issues.append(
                        f"VIX CONFLICT: VIX={vix_close:.1f} indicates COMPLACENCY "
                        f"but brief says risk_sentiment='{risk_sentiment}'."
                    )
                    risk_score += 0.20
        except Exception as e:
            logger.warning("BriefContaminationGuard: VIX check failed (fail-closed penalty): %s", e)
            issues.append(f"VIX check unavailable: {e}")
            risk_score += 0.25

        # Check 5: Sticky-currency DB availability (fail-closed penalty when history query fails)
        _, sticky_err = await BriefContaminationGuard._query_sticky_currencies(session, store=repo)
        if sticky_err is not None:
            logger.warning("BriefContaminationGuard: Sticky-currency check failed (fail-closed): %s", sticky_err)
            issues.append(f"Sticky-currency check unavailable: {sticky_err}")
            risk_score += 0.50

        if confidence < 0.40:
            issues.append(
                f"LOW CONFIDENCE BRIEF: Stage 1 confidence={confidence:.0%}. "
                f"High contamination risk — Stage 2 agents may anchor on low-quality brief."
            )
            risk_score += 0.15

        risk_score = min(risk_score, 1.0)
        is_safe = risk_score < 0.50

        if issues:
            logger.warning(
                "BriefContaminationGuard: %d issues found (risk_score=%.2f, is_safe=%s)",
                len(issues),
                risk_score,
                is_safe,
            )
            for issue in issues:
                logger.warning("  -> %s", issue)

        return is_safe, issues, risk_score

    @staticmethod
    async def compute_per_symbol_safety(
        session: Any,
        brief_data: dict[str, Any],
        symbols: list[str],
        settings: Optional[dict[str, Any]] = None,
        *,
        store: Optional[ProtocolStorePort] = None,
    ) -> dict[str, dict[str, Any]]:
        """
        Compute per-symbol safety assessment using batched temporal CDS (`F6-CRIT-30`: 4 queries total
        for brief_ts/vix_ts/GROUP BY symbol OHLCV & indicators instead of 4*N serial roundtrips).
        """
        from monika.application.protocol.enhanced_cds import compute_composite_cds, get_cds_thresholds_async

        repo = resolve_port("protocol_store", ProtocolStorePort, store)
        thresholds = await get_cds_thresholds_async(session, settings, store=repo)
        result: dict[str, dict[str, Any]] = {}

        # Batch-fetch temporal timestamps ONCE per cycle across all symbols
        prefetched_temporal: Optional[BatchedTemporalTimestamps] = None
        if symbols:
            try:
                now = clock.now()
                weekday = now.weekday()
                is_weekend = weekday >= 5
                is_monday_open = weekday == 0 and now.hour < 4
                include_vix = not (is_weekend or is_monday_open)
                eod_cutoff = clock.get_eod_cutoff(now) if include_vix else None
                prefetched_temporal = await repo.get_batched_temporal_timestamps(
                    symbols,
                    now=now,
                    eod_cutoff=eod_cutoff,
                    include_vix=include_vix,
                    tx=session,
                )
            except Exception as batch_err:
                logger.warning(
                    "[BriefContaminationGuard] Batched temporal CDS query failed (fail-closed): %s", batch_err
                )
                prefetched_temporal = BatchedTemporalTimestamps()

        for symbol in symbols:
            try:
                cds, breakdown = await compute_composite_cds(
                    session,
                    symbol,
                    brief_data,
                    settings=settings,
                    prefetched_temporal=prefetched_temporal,
                    store=repo,
                )

                if cds < thresholds["warning"]:
                    safety_level = "safe"
                    context = ""
                elif cds < thresholds["sync_trigger"]:
                    safety_level = "warning"
                    context = _build_warning_context(symbol, cds, breakdown)
                elif cds < thresholds["block_buysell"]:
                    safety_level = "sync_required"
                    context = _build_contextmerge_prompt(symbol, cds, breakdown)
                elif cds < thresholds["abort_all"]:
                    safety_level = "block_buysell"
                    context = _build_contextmerge_prompt(symbol, cds, breakdown, force_wait=True)
                else:
                    safety_level = "abort"
                    context = f"[SSVP ABORT] CDS={cds:.2f} for {symbol} exceeds abort threshold. Skipping analysis."

                result[symbol] = {
                    "safety_level": safety_level,
                    "cds": cds,
                    "breakdown": breakdown,
                    "context": context,
                }
            except Exception as e:
                logger.error("Per-symbol safety check failed for %s: %s", symbol, e)
                result[symbol] = {
                    "safety_level": "block_buysell",
                    "cds": 1.0,
                    "breakdown": {"error": str(e)},
                    "context": f"[SSVP BLOCK] Contamination check failed with exception: {e}",
                }

        return result

    @staticmethod
    async def check_magnitude_based_staleness(
        session: Any,
        symbol: str,
        brief_generated_at: datetime,
        settings: Optional[dict[str, Any]] = None,
        *,
        store: Optional[ProtocolStorePort] = None,
    ) -> tuple[bool, str]:
        """Check if brief is stale based on price movement magnitude since brief generation."""
        default_threshold = 0.35
        if settings:
            thresholds = settings.get("ssvp", {}).get("magnitude_staleness_thresholds", {})
            threshold_pct = float(thresholds.get(symbol, thresholds.get("default", default_threshold)))
        else:
            threshold_pct = default_threshold

        now = datetime.now(timezone.utc)
        brief_time = (
            brief_generated_at.replace(tzinfo=timezone.utc) if brief_generated_at.tzinfo is None else brief_generated_at
        )

        repo = resolve_port("protocol_store", ProtocolStorePort, store)
        bars = await repo.list_h4_bars_around_time(symbol, center_time=brief_time, window_hours=4, tx=session)
        if bars:

            def _diff(b: Any) -> float:
                b_ts = b.timestamp if b.timestamp.tzinfo else b.timestamp.replace(tzinfo=timezone.utc)
                return abs((b_ts - brief_time).total_seconds())

            price_at_brief = min(bars, key=_diff)
        else:
            price_at_brief = None

        current_price_bar = await repo.get_latest_h4_bar(symbol, tx=session)
        if not price_at_brief or not current_price_bar:
            return False, ""

        if price_at_brief.close <= 0:
            return False, ""

        price_change_pct = abs((current_price_bar.close - price_at_brief.close) / price_at_brief.close * 100)
        if price_change_pct > threshold_pct:
            age_hours = (now - brief_time).total_seconds() / 3600
            return True, (
                f"PRICE-STALE BRIEF: {symbol} moved {price_change_pct:.2f}% "
                f"since brief generation ({age_hours:.1f}h ago). "
                f"Threshold: {threshold_pct:.2f}%. "
                f"Macro bias in brief may no longer apply to current price levels. "
                f"Weight technical analysis over macro brief for this symbol."
            )

        return False, ""


def _build_warning_context(symbol: str, cds: float, breakdown: dict[str, Any]) -> str:
    """Light warning for CDS in warning range."""
    dominant = breakdown.get("dominant_dimension", "unknown")
    return (
        f"\\n[PERINGATAN] [SSVP WARNING — {symbol}] Context Divergence Score={cds:.2f} "
        f"(dominant: {dominant}). "
        f"Minor inconsistency detected between data sources. "
        f"Apply normal analysis. If submitting BUY/SELL, your rationale MUST explicitly state which source you trust "
        f"(e.g. 'I trust price action because...' or 'I trust the brief because...')."
    )


def _build_contextmerge_prompt(symbol: str, cds: float, breakdown: dict[str, Any], force_wait: bool = False) -> str:
    """Build explicit ContextMerge adjudication prompt per research protocol."""
    spatial = float(breakdown.get("spatial", 0))
    temporal = float(breakdown.get("temporal", 0))
    task = float(breakdown.get("task", 0))

    dominant_issues: list[str] = []
    if spatial > 0.25:
        dominant_issues.append(
            f"Stage 1 macro bias conflicts with recent {symbol} price action (spatial CDS={spatial:.2f})"
        )
    if temporal > 0.25:
        dominant_issues.append(
            f"Data sources are from significantly different time points (temporal CDS={temporal:.2f})"
        )
    if task > 0.25:
        dominant_issues.append(
            f"Current decision would dramatically contradict recent analysis history (task CDS={task:.2f})"
        )

    force_wait_instruction = (
        (
            "\\n MANDATORY: Due to HIGH CDS, inspect technical structure and submit WAIT unless you can provide "
            "an extremely clear and specific adjudication resolving ALL conflicts above. "
            "Ambiguous rationale = WAIT submission required.\\n"
        )
        if force_wait
        else ""
    )

    return f"""
╔══════════════════════════════════════════════════════════════════╗
║ SSVP CONTEXT MERGE REQUIRED: CONFLICTING DATA DETECTED
╚══════════════════════════════════════════════════════════════════╝
Context Divergence Score (CDS) = {cds:.2f} (HIGH RISK OF HALLUCINATION)

Conflict Details:
{chr(10).join(f"- {issue}" for issue in dominant_issues)}

{force_wait_instruction}
YOUR INSTRUCTIONS:
1. DO NOT simply blend conflicting signals (e.g., "brief is
   bullish, but H4 price dropped 0.3% since brief."

2. EVALUATE SOURCE AUTHORITY:
   • Which data source is MORE RECENT?
   • Which is MORE SPECIFIC to current conditions?
   • Which has been MORE ACCURATE recently (per performance notes)?

3. RESOLVE: State your decision explicitly in your rationale:
   "I trust [PRICE ACTION / STAGE 1 BRIEF] because [SPECIFIC REASON]."
   OR: "This contradiction is unresolvable → submitting WAIT."

4. APPLY: Use the resolved belief for ALL remaining analysis steps.

VALIDATION: Your rationale in submit_asset_analysis MUST contain
one of these adjudication markers:
  → "I trust price action because..."
  → "I trust the brief because..."
  → "Contradiction unresolved → WAIT"
  → "Brief overrides because..."
  → "Price action overrides because..."

Failure to include adjudication = system will require WAIT decision.
━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━
"""
