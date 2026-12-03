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
    "SPX500": ("us500", "spx500", "s&p 500", "sp500"),
    "US100": ("us100", "nas100", "ustec", "nasdaq"),
    "USTEC": ("us100", "nas100", "ustec", "nasdaq"),
    "NAS100": ("us100", "nas100", "ustec", "nasdaq"),
    "GER40": ("ger40", "de40", "de30", "dax"),
    "DE40": ("ger40", "de40", "de30", "dax"),
    "JP225": ("jp225", "nikkei", "nikkei 225"),
    "US30": ("us30", "dow", "dow jones"),
    "UK100": ("uk100", "ftse", "ftse 100"),
    "USOIL": ("usoil", "xtiusd", "wti", "minyak", "crude oil"),
    "XTIUSD": ("usoil", "xtiusd", "wti", "minyak", "crude oil"),
    "UKOIL": ("ukoil", "xbrusd", "brent"),
    "XBRUSD": ("ukoil", "xbrusd", "brent"),
    "BTCUSD": ("btcusd", "btc/usd", "bitcoin"),
    "ETHUSD": ("ethusd", "eth/usd", "ethereum"),
    "SOLUSD": ("solusd", "sol/usd", "solana"),
    "DXY": ("dxy", "dollar index", "indeks dolar", "usd index"),
    "VIX": ("vix", "volatility index", "fear index"),
}

_NEGATED_SYMBOL_CLAUSE_RE = re.compile(
    r"\b(?:jangan|bukan|tanpa|tidak\s+usah|gak\s+usah|ga\s+usah|stop|hindari|kecuali|"
    r"do\s+not|don't|without|except|instead\s+of)\s+"
    r"(?:bahas|jelaskan|cek|tampilkan|analisis|analisa|mention|discuss|include|focus\s+on|talk\s+about)?"
    r"[^.,;!?\n]{0,40}",
    re.IGNORECASE,
)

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
    r"spread|slippage|commission|swap|fee|balance|saldo|equity|ekuitas|margin(?:\s*(?:free|dibutuhkan|diperlukan|awal|total|required))?|notional|contract\s*size|profit|loss|pnl|floating|"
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
    r"\b(?:sl|tp|stop[\s_-]*loss|take[\s_-]*profit|invalidation|invalidasi|target|support|resistance|supply|demand|"
    r"order\s*block|fvg|liquidity|sweep|entry|limit|level|menguji|uji|retest(?:ing)?|menuju|rally|rebound|pullback|"
    r"koreksi|breakout|breakdown|tembus|menembus|skenario|scenario|proyeksi|projection|kisaran|zona|zone|area|"
    r"range|upside|downside|short[\s_-]*covering|overshoot)\b",
    re.IGNORECASE,
)

_NON_PRICE_SCALAR_SUFFIX_RE = re.compile(
    r"^\s*(?:jobs?|payrolls?|claims?|layoffs?|job\s+cuts?|workers?|employees?|"
    r"pekerjaan|klaim|phk|tenaga\s+kerja|%|persen|percent|lots?|pips?|points?|bars?|candles?|bps)\b",
    re.IGNORECASE,
)

_SURVEY_CONSENSUS_PREFIX_RE = re.compile(
    r"\b(?:konsensus|consensus|bloomberg|reuters|wsj|adp|nfp|payroll|payrolls|jobless|claims?|"
    r"estimasi|perkiraan|survei|survey|economist|ekonom|whisper)\b[^.!?\n]{0,48}$",
    re.IGNORECASE,
)


def _extract_ununitized_scalars(text_slice: str, out_scalars: List[float]) -> None:
    """Extract numeric tokens from verified payload text while skipping macro headcount/pct quantities."""
    for m in _PRICE_TOKEN_RE.finditer(text_slice):
        suffix = text_slice[m.end() : min(len(text_slice), m.end() + 24)]
        if _NON_PRICE_SCALAR_SUFFIX_RE.match(suffix):
            continue
        v_tok = float(m.group(1).replace(",", ""))
        if _is_valid_price(v_tok):
            out_scalars.append(v_tok)


def _same_sentence_window(text: str, start: int, end: int) -> str:
    """Return a context window around `[start, end)` bounded strictly by sentence/paragraph breaks."""
    left_bound = max(0, start - 64)
    idx = start - 1
    while idx >= left_bound:
        ch = text[idx]
        if ch in "\n;!?":
            left_bound = idx + 1
            break
        if ch == "." and (idx + 1 >= len(text) or text[idx + 1].isspace()):
            left_bound = idx + 1
            break
        idx -= 1

    right_bound = min(len(text), end + 48)
    idx = end
    while idx < right_bound:
        ch = text[idx]
        if ch in "\n;!?":
            right_bound = idx
            break
        if ch == "." and (idx + 1 >= len(text) or text[idx + 1].isspace()):
            right_bound = idx
            break
        idx += 1

    return text[left_bound:right_bound]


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

_NON_PRICE_ID_PREFIX_RE = re.compile(
    r"(?:mock\s+ticket|ticket|order\s*(?:id|#)?|trade\s*(?:id|#)?|position\s*(?:id|#)?|"
    r"analysis\s*(?:id|#)?|brief\s*(?:id|#)?|login|account\s*(?:id|#)?|server|id|nomor|no\.?)"
    r"\s*[:=#-]?\s*#?\s*$",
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
    "exit_price",
    "fill_price",
    "executed_price",
    "avg_price",
    "sl",
    "tp",
    "tp1",
    "tp2",
    "stop_loss",
    "take_profit",
    "stop_price",
    "trigger_price",
    "entry_zone_low",
    "entry_zone_high",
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


def _scan_text_for_symbols(text: str, known: Iterable[str]) -> List[str]:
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
    # Strip negated symbol clauses (e.g. "jangan bahas US500 saja!") before scanning
    positive_user = _NEGATED_SYMBOL_CLAUSE_RE.sub(" ", cleaned_user)
    found = _scan_text_for_symbols(positive_user, known)
    if found:
        return found
    if prior_messages and _FOLLOWUP_PRONOUN_RE.search(cleaned_user):
        for msg in reversed(prior_messages):
            if str(msg.get("role", "")).lower() != "user":
                continue
            content = msg.get("content")
            if isinstance(content, str):
                prev_clean = _NEGATED_SYMBOL_CLAUSE_RE.sub(
                    " ", re.sub(r"<volatile_overlay>[\s\S]*?</volatile_overlay>", "", content)
                )
                prev_syms = _scan_text_for_symbols(prev_clean, known)
                if prev_syms:
                    return prev_syms[:2]
    return []


def _collect_prices_from_payload(
    payload: Any,
    out_prices: List[float],
    symbols_seen: Set[str],
    depth: int = 0,
    out_scalars: Optional[List[float]] = None,
) -> None:
    if depth > 4:
        return
    if isinstance(payload, dict):
        for sym_key in ("symbol", "asset1", "asset2", "symbol1", "symbol2", "pair"):
            sym_val = payload.get(sym_key)
            if isinstance(sym_val, str) and sym_val.strip():
                symbols_seen.add(re.sub(r"[^A-Z0-9]", "", sym_val.upper()))
        for key in _PRICE_DICT_KEYS:
            val = payload.get(key)
            if isinstance(val, (int, float, str)) and not isinstance(val, bool) and _is_valid_price(val):
                out_prices.append(float(val))
        for k, val in payload.items():
            if out_scalars is not None:
                if isinstance(k, str) and any(ch.isdigit() for ch in k):
                    for m in _PRICE_TOKEN_RE.finditer(k[:200]):
                        v_key = float(m.group(1).replace(",", ""))
                        if _is_valid_price(v_key):
                            out_scalars.append(v_key)
                if isinstance(val, (int, float)) and not isinstance(val, bool):
                    abs_val = abs(float(val))
                    if _is_valid_price(abs_val):
                        out_scalars.append(abs_val)
                elif isinstance(val, str) and k in (
                    "summary",
                    "title",
                    "rationale",
                    "content",
                    "message",
                    "details",
                    "answer",
                    "digest",
                    "digest_text",
                    "narrative",
                ):
                    _extract_ununitized_scalars(val[:8000], out_scalars)
            if isinstance(val, (dict, list)):
                _collect_prices_from_payload(val, out_prices, symbols_seen, depth + 1, out_scalars=out_scalars)
    else:
        for item in payload[:200]:
            if isinstance(item, (dict, list)):
                _collect_prices_from_payload(item, out_prices, symbols_seen, depth + 1, out_scalars=out_scalars)
            elif out_scalars is not None and isinstance(item, str):
                _extract_ununitized_scalars(item[:500], out_scalars)


def _extract_prior_verified_numbers(prior_messages: Optional[Sequence[Dict[str, Any]]]) -> List[float]:
    """Collect grounded numeric anchors already present in prior assistant/tool messages of this conversation."""
    if not prior_messages:
        return []
    nums: List[float] = []
    for msg in prior_messages[-24:]:
        role = str(msg.get("role", "")).lower()
        if role not in ("assistant", "tool"):
            continue
        content = msg.get("content")
        text = content if isinstance(content, str) else ""
        if not text:
            continue
        for m in _PRICE_TOKEN_RE.finditer(text[:8000]):
            val = float(m.group(1).replace(",", ""))
            if _is_valid_price(val):
                nums.append(val)
    return sorted(set(round(v, 5) for v in nums))[:256]


def _build_derived_price_references(verified_prices: Sequence[float]) -> List[float]:
    """Build mathematically derived ratios/products/diffs (e.g. Gold/Silver ratio, synthetic crosses, spreads)."""
    uniq = sorted(set(round(p, 5) for p in verified_prices if p > 0))[:32]
    derived: List[float] = []
    for i, a in enumerate(uniq):
        for j, b in enumerate(uniq):
            if i == j or b <= 0:
                continue
            ratio = a / b
            if _is_valid_price(ratio):
                derived.append(round(ratio, 5))
            if i < j:
                prod = a * b
                if _is_valid_price(prod):
                    derived.append(round(prod, 5))
                derived.append(round(abs(a - b), 5))
    return derived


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
            tname, arg_sym = call_meta.get(tid, ("tool", ""))
            if isinstance(raw_content, str):
                stripped_raw = re.sub(
                    r"^<untrusted_(?:external_content|document)[^>]*>\s*|\s*</untrusted_(?:external_content|document)>$",
                    "",
                    raw_content.strip(),
                ).strip()
                try:
                    parsed = json.loads(stripped_raw)
                except ValueError:
                    txt_scalars: List[float] = []
                    for m in _PRICE_TOKEN_RE.finditer(stripped_raw[:8000]):
                        v_txt = float(m.group(1).replace(",", ""))
                        if _is_valid_price(v_txt):
                            txt_scalars.append(v_txt)
                    txt_syms = set(_scan_text_for_symbols(stripped_raw[:4000], _BASE_KNOWN_SYMBOLS))
                    if arg_sym:
                        txt_syms.add(arg_sym)
                    if (
                        txt_scalars
                        or txt_syms
                        or (
                            tname in ("read_file", "search_files", "retrieve_spilled_context")
                            and stripped_raw
                            and not stripped_raw.startswith("[ERROR]")
                        )
                    ):
                        evidence.append(
                            {
                                "tool": tname,
                                "symbols": sorted(txt_syms),
                                "prices": [],
                                "scalars": sorted(set(round(s, 5) for s in txt_scalars))[:512],
                            }
                        )
                    continue
            if not isinstance(parsed, (dict, list)):
                continue
            if isinstance(parsed, dict) and (
                parsed.get("error") or parsed.get("status") in ("error", "failed", "blocked")
            ):
                continue
            prices: List[float] = []
            scalars: List[float] = []
            syms: Set[str] = set()
            _collect_prices_from_payload(parsed, prices, syms, out_scalars=scalars)
            if isinstance(parsed, dict) and isinstance(parsed.get("preview"), str):
                for m in _PRICE_TOKEN_RE.finditer(parsed["preview"][:8000]):
                    v_prev = float(m.group(1).replace(",", ""))
                    if _is_valid_price(v_prev):
                        scalars.append(v_prev)
            if arg_sym:
                syms.add(arg_sym)
            is_non_error_success = isinstance(parsed, dict) and (
                parsed.get("status") in ("success", "spilled_to_disk") or parsed.get("_spill_status") == "truncated"
            )
            if prices or syms or scalars or is_non_error_success:
                dedup_prices = sorted(set(round(p, 5) for p in prices))[:512]
                dedup_scalars = sorted(set(round(s, 5) for s in scalars))[:512]
                evidence.append(
                    {
                        "tool": tname,
                        "symbols": sorted(syms),
                        "prices": dedup_prices,
                        "scalars": dedup_scalars,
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

        # Exclude signed negative values (scores, deltas, PnL, correlations — never spot prices)
        if prefix.rstrip().endswith(("-", "\u2212")):
            continue
        # Exclude ratios (1:2.5, 1.5:1), percentages, lot counts, macro headcounts, dates, years, ports, and indicators
        if re.search(r"\b\d+\s*:$", prefix.rstrip()) or re.match(r"^\s*:\s*\d", suffix):
            continue
        if re.match(
            r"^\s*(?:%|persen|percent|lots?|pips?|points?|bars?|candles?|ms|s|x\b|"
            r"(?:jobs?|payrolls?|claims?|layoffs?|job\s+cuts?|workers?|pekerjaan|klaim|phk)\b)",
            suffix,
            re.IGNORECASE,
        ):
            continue
        if _INDICATOR_CONTEXT_RE.search(prefix) or _NON_PRICE_ID_PREFIX_RE.search(prefix):
            continue
        if "$" not in match.group(0) and _SURVEY_CONSENSUS_PREFIX_RE.search(prefix):
            continue

        val = float(raw_token.replace(",", ""))
        if val <= 0:
            continue
        if raw_token.isdigit():
            int_val = int(raw_token)
            if 1900 <= int_val <= 2099 or int_val in _IGNORED_PORTS:
                continue

        window = _same_sentence_window(clean_text, start, end)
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
    if symbol == "XAUUSD" and re.search(r"\bxau\b", low):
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
        if tool_calls_made > 0 and tool_evidence and not has_proposed_action:
            return GroundingVerdict(
                passed=False,
                reason="empty_reply_after_tool_calls",
                directive=(
                    "[GROUNDING VERIFICATION GUARD]: Your previous draft was empty despite receiving "
                    "verified tool outputs. Write the complete, concrete answer now citing the verified tool data."
                ),
            )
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
    is_truncated_stub = alnum_len < 20 or (alnum_len < 40 and not reply_text.rstrip().endswith((".", "!", "?")))
    if (
        tool_calls_made > 0
        and tool_evidence
        and not has_proposed_action
        and is_truncated_stub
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

    # 3. Numeric provenance verification against fetched tool prices (skip when a PendingAction was already emitted)
    if tool_calls_made > 0 and claimed_prices and tool_evidence and not has_proposed_action:
        verified_prices: List[float] = [
            float(p) for item in tool_evidence for p in (item.get("prices") or ()) if _is_valid_price(p)
        ]

        if verified_prices:
            verified_scalars: List[float] = [
                float(s) for item in tool_evidence for s in (item.get("scalars") or ()) if _is_valid_price(s)
            ]
            prior_nums = _extract_prior_verified_numbers(prior_messages)
            derived_refs = _build_derived_price_references(verified_prices)
            all_grounded_refs = verified_prices + verified_scalars + prior_nums + derived_refs

            high_prices = [p for p in verified_prices if p >= 100.0]
            low_prices = [p for p in verified_prices if p < 100.0]

            def _in_instrument_price_band(val: float) -> bool:
                for hp in high_prices:
                    if hp * 0.45 <= val <= hp * 2.2:
                        return True
                for lp in low_prices:
                    if lp * 0.35 <= val <= lp * 2.5:
                        return True
                return False

            def _matches_any(val: float, refs: Sequence[float], tol: float) -> bool:
                return any(abs(val - ref) / max(abs(ref), 1e-9) <= tol for ref in refs)

            spot_claims = [val for val, is_target in claimed_prices if not is_target and _in_instrument_price_band(val)]
            target_claims = [val for val, is_target in claimed_prices if is_target and _in_instrument_price_band(val)]

            for claimed_val in spot_claims:
                if not _matches_any(claimed_val, all_grounded_refs, _SPOT_TOLERANCE):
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
                if not _matches_any(claimed_val, all_grounded_refs, _TARGET_TOLERANCE):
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
