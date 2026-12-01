# ==============================================================================
# Package: monika.application.agent.harness
# File: _grounding_provenance.py
# ==============================================================================

"""
Provider- and domain-agnostic grounding, numeric provenance, and requested-symbol
coverage verification for interactive chat and headless cron turns.
"""

from __future__ import annotations

from dataclasses import dataclass
import json
import re
from typing import Any, Dict, Iterable, List, Optional, Sequence, Set, Tuple

from monika.application.agent.harness.verification_evidence_ledger import _is_valid_price

_BASE_KNOWN_SYMBOLS: frozenset[str] = frozenset(
    {
        "XAUUSD",
        "XAGUSD",
        "EURUSD",
        "GBPUSD",
        "USDJPY",
        "AUDUSD",
        "USDCAD",
        "USDCHF",
        "NZDUSD",
        "BTCUSD",
        "ETHUSD",
        "SOLUSD",
        "US500",
        "SPX500",
        "US100",
        "NAS100",
        "USTEC",
        "US30",
        "GER40",
        "DE40",
        "UK100",
        "JP225",
        "USOIL",
        "UKOIL",
        "XTIUSD",
        "XBRUSD",
        "NATGAS",
        "DXY",
        "VIX",
    }
)

_COLLOQUIAL_SYMBOL_ALIASES: Tuple[Tuple[re.Pattern[str], str], ...] = (
    (re.compile(r"\b(?:emas|gold)\b", re.IGNORECASE), "XAUUSD"),
    (re.compile(r"\b(?:perak|silver)\b", re.IGNORECASE), "XAGUSD"),
    (re.compile(r"\b(?:minyak|crude\s*oil|wti)\b", re.IGNORECASE), "USOIL"),
    (re.compile(r"\b(?:nasdaq)\b", re.IGNORECASE), "US100"),
    (re.compile(r"\b(?:s&p\s*500|sp500)\b", re.IGNORECASE), "US500"),
    (re.compile(r"\b(?:bitcoin)\b", re.IGNORECASE), "BTCUSD"),
)

_SYMBOL_REVERSE_TERMS: Dict[str, Tuple[str, ...]] = {
    "XAUUSD": ("xauusd", "xau/usd", "emas", "gold"),
    "XAGUSD": ("xagusd", "xag/usd", "perak", "silver"),
    "US500": ("us500", "spx500", "s&p 500", "sp500"),
    "US100": ("us100", "nas100", "ustec", "nasdaq"),
    "USOIL": ("usoil", "xtiusd", "wti", "minyak", "crude oil"),
    "BTCUSD": ("btcusd", "btc/usd", "bitcoin"),
}

_FOLLOWUP_PRONOUN_RE = re.compile(
    r"\b(?:yang\s+tadi|lanjutannya|gimana\s+tadi|bagaimana\s+tadi|untuk\s+itu|that\s+one|same\s+pair|"
    r"harga\s*(?:terkini|saat\s*ini|live|sekarang)|analisis(?:mu|nya)|prediksi(?:mu|nya)|"
    r"current\s*price|live\s*price|your\s*analysis)\b",
    re.IGNORECASE,
)

_PRICE_TOKEN_RE = re.compile(
    r"(?<![A-Za-z0-9_/.:#])(?:\$)?(\d{1,3}(?:,\d{3})+(?:\.\d{1,5})?|\d{4,6}(?:\.\d{1,5})?|\d{1,3}\.\d{2,5})(?![A-Za-z0-9_%])"
)

_INDICATOR_CONTEXT_RE = re.compile(
    r"\b(?:rsi|atr|ema|sma|macd|stoch(?:astic)?|adx|cci|bbands?|bollinger|period|bar|candle|pip|pips|"
    r"spread|slippage|commission|swap|fee|balance|saldo|equity|ekuitas|margin(?:\s*free)?|profit|loss|pnl|floating|"
    r"lot|lots|volume|size|leverage|margin\s*level|win\s*rate|sharpe|sortino|calmar|kelly|hurst|drawdown|"
    r"risk|risiko|reward|ratio|rasio|r:r|rr|score|confidence|prob(?:ability)?|yields?|cpi|pmi|gdp|nfp|dxy|vix|funding|"
    r"ekspektasi|expectation|forecast|konsensus|consensus|previous|sebelumnya|actual|aktual|buffer|minimal|min|max|maksimal|maks|"
    r"rp|idr|bunga|interest|tahun|bulan|rate|"
    r"z-?score|beta|alpha|distance|jarak|selisih|change|perubahan|delta|line|baris|port|year|tok(?:en)?s?)"
    r"(?:[\s_\-]*\(?\d{1,3}\)?)?(?:\s*(?:k/d|h4|h1|d1|m15|m5|y/y|m/m))?"
    r"\s*(?:di|at|is|sebesar|level|sekitar|>=|<=|>|<|±|~|[:=\-(/])?\s*[+\-\$€£]*\s*$",
    re.IGNORECASE,
)

_TARGET_LEVEL_CONTEXT_RE = re.compile(
    r"\b(?:sl|tp|stop[\s_-]*loss|take[\s_-]*profit|invalidation|invalidasi|target|support|resistance|supply|demand|order\s*block|fvg|liquidity|sweep|entry|limit|level)\b",
    re.IGNORECASE,
)

_LIVE_PRICE_CLAIM_RE = re.compile(
    r"\b(?:harga\s*(?:terkini|saat\s*ini|sekarang|live|spot)|kutipan\s*(?:harga|saat\s*ini|terkini)|"
    r"current\s*price|live\s*price|spot\s*price|diperdagangkan\s*di|bergerak\s*di\s*kisaran|"
    r"posisi\s*(?:aktif|berjalan|terbuka)|open\s*position|running\s*pnl|floating|equity|saldo(?!\s+akhir)|balance)\b",
    re.IGNORECASE,
)

_PURE_EDU_QUERY_RE = re.compile(
    r"\b(?:jelaskan\s+perbedaan|apa\s+itu|apa\s+pengertian|definisi|cara\s+hitung|rumus|"
    r"bunga\s+majemuk|compound\s+interest|hitung\s+(?:dengan\s+presisi|matematika|bunga|cicilan|investasi)|"
    r"what\s+is\s+the\s+difference|explain\s+what|how\s+to\s+calculate)\b",
    re.IGNORECASE,
)

_FAIL_CLOSED_UNAVAIL_RE = re.compile(
    r"(?:data\s+(?:live|pasar|harga|real-?time)\s+(?:tidak|belum)\s+tersedia|"
    r"tidak\s+dapat\s+(?:memberikan|memastikan|mengambil)\s+(?:angka|harga|data)|"
    r"live\s+(?:verified\s+)?(?:market\s+)?data\s+(?:is\s+)?(?:currently\s+)?unavailable|"
    r"refusing\s+to\s+fabricate|cannot\s+verify\s+live\s+(?:price|market))",
    re.IGNORECASE,
)

_IGNORED_PORTS: frozenset[int] = frozenset({3000, 5432, 6379, 8000, 8080, 8443})
_PRICE_DICT_KEYS: Tuple[str, ...] = (
    "bid",
    "ask",
    "mid",
    "price",
    "last",
    "last_price",
    "current_price",
    "close",
    "open",
    "high",
    "low",
    "entry",
    "entry_price",
    "sl",
    "tp",
    "stop_loss",
    "take_profit",
    "zone_low",
    "zone_high",
    "low_price",
    "high_price",
    "ema_20",
    "ema_50",
    "ema_200",
    "sma_20",
    "sma_50",
    "sma_200",
    "vwap",
    "support",
    "resistance",
    "bb_upper",
    "bb_middle",
    "bb_lower",
)
_SPOT_TOLERANCE: float = 0.02
_TARGET_TOLERANCE: float = 0.10


@dataclass(frozen=True)
class GroundingVerdict:
    """Result of evaluating a candidate reply for live grounding, provenance, and symbol coverage."""

    passed: bool
    reason: str = ""
    directive: str = ""
    missing_symbols: Tuple[str, ...] = ()


def is_fail_closed_unavailability_reply(reply_text: str) -> bool:
    """Return True when the reply explicitly discloses missing live data rather than fabricating numbers."""
    return bool(reply_text and _FAIL_CLOSED_UNAVAIL_RE.search(reply_text))


def _build_known_symbols(extra_symbols: Optional[Iterable[str]] = None) -> Set[str]:
    known = set(_BASE_KNOWN_SYMBOLS)
    if extra_symbols:
        for sym in extra_symbols:
            clean = re.sub(r"[^A-Z0-9]", "", str(sym or "").upper())
            if len(clean) >= 3:
                known.add(clean)
    return known


def _scan_text_for_symbols(text: str, known: Set[str]) -> List[str]:
    if not text:
        return []
    found: List[str] = []
    upper_normalized = re.sub(r"[/_\-]", "", text.upper())
    for sym in sorted(known, key=len, reverse=True):
        if re.search(rf"(?<![A-Z0-9]){re.escape(sym)}(?![A-Z0-9])", upper_normalized) and sym not in found:
            found.append(sym)
    for pat, canonical in _COLLOQUIAL_SYMBOL_ALIASES:
        if pat.search(text) and canonical not in found:
            found.append(canonical)
    return found


def extract_requested_symbols(
    user_text: str,
    *,
    prior_messages: Optional[Sequence[Dict[str, Any]]] = None,
    extra_symbols: Optional[Iterable[str]] = None,
) -> List[str]:
    """Extract explicitly requested market symbols (plus colloquial aliases and pronoun carry-over)."""
    known = _build_known_symbols(extra_symbols)
    cleaned_user = re.sub(r"<volatile_overlay>[\s\S]*?</volatile_overlay>", "", user_text or "")
    found = _scan_text_for_symbols(cleaned_user, known)
    if found:
        return found
    if prior_messages and _FOLLOWUP_PRONOUN_RE.search(cleaned_user):
        for msg in reversed(prior_messages):
            if str(msg.get("role", "")).lower() != "user":
                continue
            content = msg.get("content")
            if isinstance(content, str):
                prev_syms = _scan_text_for_symbols(
                    re.sub(r"<volatile_overlay>[\s\S]*?</volatile_overlay>", "", content),
                    known,
                )
                if prev_syms:
                    return prev_syms[:2]
    return []


def _collect_prices_from_payload(payload: Any, out_prices: List[float], symbols_seen: Set[str], depth: int = 0) -> None:
    if depth > 4:
        return
    if isinstance(payload, dict):
        sym_val = payload.get("symbol")
        if isinstance(sym_val, str) and sym_val.strip():
            symbols_seen.add(re.sub(r"[^A-Z0-9]", "", sym_val.upper()))
        for key in _PRICE_DICT_KEYS:
            val = payload.get(key)
            if isinstance(val, (int, float, str)) and _is_valid_price(val):
                out_prices.append(float(val))
        for val in payload.values():
            if isinstance(val, (dict, list)):
                _collect_prices_from_payload(val, out_prices, symbols_seen, depth + 1)
    else:
        for item in payload[:15]:
            if isinstance(item, (dict, list)):
                _collect_prices_from_payload(item, out_prices, symbols_seen, depth + 1)


def extract_tool_evidence(messages: Sequence[Dict[str, Any]]) -> List[Dict[str, Any]]:
    """Extract compact verified numeric facts from executed non-error tool results."""
    call_meta: Dict[str, Tuple[str, str]] = {}
    evidence: List[Dict[str, Any]] = []

    for msg in messages:
        role = str(msg.get("role", "")).lower()
        if role == "assistant":
            for tc in msg.get("tool_calls") or []:
                if not isinstance(tc, dict):
                    continue
                tc_id = str(tc.get("id") or "")
                fn_raw = tc.get("function")
                fn: Dict[str, Any] = fn_raw if isinstance(fn_raw, dict) else {}
                name = str(fn.get("name") or tc.get("name") or "")
                args = tc.get("input") or fn.get("arguments") or {}
                if isinstance(args, str):
                    try:
                        args = json.loads(args)
                    except ValueError:
                        args = {}
                sym = re.sub(r"[^A-Z0-9]", "", str(args.get("symbol", "")).upper()) if isinstance(args, dict) else ""
                if tc_id:
                    call_meta[tc_id] = (name, sym)
            content = msg.get("content")
            if isinstance(content, list):
                for block in content:
                    if isinstance(block, dict) and block.get("type") == "tool_use":
                        bid = str(block.get("id") or "")
                        bname = str(block.get("name") or "")
                        binp_raw = block.get("input")
                        binp: Dict[str, Any] = binp_raw if isinstance(binp_raw, dict) else {}
                        bsym = re.sub(r"[^A-Z0-9]", "", str(binp.get("symbol", "")).upper())
                        if bid:
                            call_meta[bid] = (bname, bsym)

        tool_payloads: List[Tuple[str, Any]] = []
        if role == "tool":
            tool_payloads.append((str(msg.get("tool_call_id") or ""), msg.get("content")))
        elif role == "user" and isinstance(msg.get("content"), list):
            for block in msg["content"]:
                if isinstance(block, dict) and block.get("type") == "tool_result":
                    tool_payloads.append((str(block.get("tool_use_id") or ""), block.get("content")))

        for tid, raw_content in tool_payloads:
            parsed: Any = raw_content
            if isinstance(raw_content, str):
                try:
                    parsed = json.loads(raw_content)
                except ValueError:
                    continue
            if not isinstance(parsed, (dict, list)):
                continue
            if isinstance(parsed, dict) and (
                parsed.get("error") or parsed.get("status") in ("error", "failed", "blocked")
            ):
                continue
            prices: List[float] = []
            syms: Set[str] = set()
            _collect_prices_from_payload(parsed, prices, syms)
            tname, arg_sym = call_meta.get(tid, ("tool", ""))
            if arg_sym:
                syms.add(arg_sym)
            if prices or syms:
                dedup_prices = sorted(set(round(p, 5) for p in prices))[:12]
                evidence.append(
                    {
                        "tool": tname,
                        "symbols": sorted(syms),
                        "prices": dedup_prices,
                    }
                )
    return evidence


def extract_claimed_prices(reply_text: str) -> List[Tuple[float, bool]]:
    """Extract candidate price claims `(value, is_target_level)` while filtering non-price metrics."""
    if not reply_text:
        return []
    # Strip markdown emphasis so labels like `**RSI 14**: **58.40**` remain adjacent to their values
    clean_text = re.sub(r"[*_`]+", "", reply_text)
    claimed: List[Tuple[float, bool]] = []
    for match in _PRICE_TOKEN_RE.finditer(clean_text):
        raw_token = match.group(1)
        start, end = match.span()
        prefix = clean_text[max(0, start - 36) : start]
        suffix = clean_text[end : min(len(clean_text), end + 16)]

        # Exclude ratios (1:2.5, 1.5:1), percentages, lot counts, dates, years, ports, and labeled indicators
        if re.search(r"\b\d+\s*:$", prefix.rstrip()) or re.match(r"^\s*:\s*\d", suffix):
            continue
        if re.match(r"^\s*(?:%|persen|percent|lots?|pips?|points?|bars?|candles?|ms|s|x\b)", suffix, re.IGNORECASE):
            continue
        if _INDICATOR_CONTEXT_RE.search(prefix):
            continue

        val = float(raw_token.replace(",", ""))
        if val <= 0:
            continue
        if raw_token.isdigit():
            int_val = int(raw_token)
            if 1900 <= int_val <= 2099 or int_val in _IGNORED_PORTS:
                continue

        window = clean_text[max(0, start - 48) : min(len(clean_text), end + 32)]
        is_target = bool(_TARGET_LEVEL_CONTEXT_RE.search(window))
        claimed.append((val, is_target))
    return claimed


def _symbol_mentioned_in_reply(symbol: str, reply_text: str) -> bool:
    low = reply_text.lower()
    if symbol.lower() in re.sub(r"[/_\-]", "", low):
        return True
    for term in _SYMBOL_REVERSE_TERMS.get(symbol, ()):
        if term in low:
            return True
    return False


def audit_grounding_and_coverage(
    *,
    user_query: str,
    reply_text: str,
    tool_calls_made: int,
    tool_evidence: Sequence[Dict[str, Any]],
    prior_messages: Optional[Sequence[Dict[str, Any]]] = None,
    extra_symbols: Optional[Iterable[str]] = None,
    has_proposed_action: bool = False,
) -> GroundingVerdict:
    """Audit an interactive or cron reply for symbol coverage, zero-tool fabrication, and price provenance."""
    if not reply_text or not reply_text.strip():
        return GroundingVerdict(passed=True)
    if is_fail_closed_unavailability_reply(reply_text):
        return GroundingVerdict(passed=True)

    known_symbols = _build_known_symbols(extra_symbols)
    requested_symbols = extract_requested_symbols(
        user_query,
        prior_messages=prior_messages,
        extra_symbols=extra_symbols,
    )

    # 0. Premature-cutoff / truncated-stub guard after successful tool calls (e.g. "•" or bare heading)
    alnum_len = len(re.findall(r"[A-Za-z0-9]", reply_text))
    if (
        tool_calls_made > 0
        and tool_evidence
        and not has_proposed_action
        and alnum_len < 40
        and not re.search(r"\d", reply_text)
    ):
        return GroundingVerdict(
            passed=False,
            reason="truncated_stub_after_tool_calls",
            directive=(
                "[GROUNDING VERIFICATION GUARD]: Your previous draft stopped prematurely with only a stub "
                f"({reply_text.strip()[:40]!r}) despite having verified tool outputs. Write the complete, "
                "concrete answer now citing the verified data from the tool results."
            ),
        )

    # 1. Requested-symbol coverage check (triggers when a substantive reply omits a requested symbol
    #    or pivots to a different symbol like US500 instead of XAUUSD; skips short PendingAction acks).
    reply_symbols = _scan_text_for_symbols(reply_text, known_symbols)
    missing_symbols = tuple(sym for sym in requested_symbols if not _symbol_mentioned_in_reply(sym, reply_text))
    is_short_action_ack = has_proposed_action and len(reply_text.strip()) < 120 and not reply_symbols
    if missing_symbols and not is_short_action_ack and (len(reply_text.strip()) >= 60 or bool(reply_symbols)):
        sym_list = ", ".join(missing_symbols)
        return GroundingVerdict(
            passed=False,
            reason=f"missing_requested_symbols:{sym_list}",
            missing_symbols=missing_symbols,
            directive=(
                f"[GROUNDING VERIFICATION GUARD]: The user explicitly asked about {sym_list}, "
                "but your draft omitted it. Call get_market_quote / relevant tools if needed and answer directly "
                f"for {sym_list} using verified live tool data."
            ),
        )

    claimed_prices = extract_claimed_prices(reply_text)
    has_live_claim = bool(_LIVE_PRICE_CLAIM_RE.search(reply_text))
    is_pure_edu = bool(_PURE_EDU_QUERY_RE.search(user_query or "")) and not requested_symbols and not has_live_claim

    # 2. Zero-tool / zero-verified-evidence live price fabrication check
    if (
        (tool_calls_made == 0 or not tool_evidence)
        and not is_pure_edu
        and claimed_prices
        and (requested_symbols or has_live_claim)
    ):
        return GroundingVerdict(
            passed=False,
            reason="ungrounded_price_claim_without_tools",
            directive=(
                "[GROUNDING VERIFICATION GUARD]: You cited specific market price levels or live account metrics "
                "without calling any live data tool in this turn. Call get_market_quote / get_portfolio_state / "
                "get_technical_indicators now and answer strictly from verified tool outputs, or state clearly "
                "that live data is unavailable."
            ),
        )

    # 3. Numeric provenance verification against fetched tool prices
    if tool_calls_made > 0 and claimed_prices and tool_evidence:
        verified_prices: List[float] = [
            float(p) for item in tool_evidence for p in (item.get("prices") or ()) if _is_valid_price(p)
        ]

        if verified_prices:
            min_ref = min(verified_prices)
            # For high-priced instruments (>=100 like Gold/Indices/BTC), ignore small-magnitude non-price metrics
            # (<10% of min quote, e.g., ATR 24.60, RSI 58.40, PMI 49.20, R:R 1.67, risk USD 32.39)
            scale_floor = (min_ref * 0.1) if min_ref >= 100.0 else 0.0
            spot_claims = [val for val, is_target in claimed_prices if not is_target and val >= scale_floor]
            target_claims = [val for val, is_target in claimed_prices if is_target and val >= scale_floor]

            for claimed_val in spot_claims:
                if not any(abs(claimed_val - ref) / max(abs(ref), 1e-9) <= _SPOT_TOLERANCE for ref in verified_prices):
                    ref_sample = ", ".join(f"{p:.4f}".rstrip("0").rstrip(".") for p in sorted(set(verified_prices))[:4])
                    return GroundingVerdict(
                        passed=False,
                        reason=f"numeric_provenance_mismatch:spot={claimed_val}",
                        directive=(
                            f"[GROUNDING VERIFICATION GUARD]: Your draft cited price {claimed_val}, which deviates "
                            f">2% from verified tool prices ({ref_sample}). Never quote stale or memorized prices. "
                            "Rewrite strictly anchored to the live verified tool outputs."
                        ),
                    )
            for claimed_val in target_claims:
                if not any(
                    abs(claimed_val - ref) / max(abs(ref), 1e-9) <= _TARGET_TOLERANCE for ref in verified_prices
                ):
                    ref_sample = ", ".join(f"{p:.4f}".rstrip("0").rstrip(".") for p in sorted(set(verified_prices))[:4])
                    return GroundingVerdict(
                        passed=False,
                        reason=f"numeric_provenance_mismatch:target={claimed_val}",
                        directive=(
                            f"[GROUNDING VERIFICATION GUARD]: Your draft cited level {claimed_val}, which deviates "
                            f">10% from verified tool prices ({ref_sample}). Re-anchor all entry/SL/TP/support/resistance "
                            "levels to the verified live tool outputs."
                        ),
                    )

    return GroundingVerdict(passed=True)


__all__ = [
    "GroundingVerdict",
    "audit_grounding_and_coverage",
    "extract_claimed_prices",
    "extract_requested_symbols",
    "extract_tool_evidence",
    "is_fail_closed_unavailability_reply",
]
