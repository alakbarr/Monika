# ==============================================================================
# Package: monika.application.agent.harness
# File: _grounding_anchors.py
# ==============================================================================

"""
Symbol extraction, wrapper-stripping, and trusted outbound-anchor helpers
for `_grounding_provenance.py`.
"""

from __future__ import annotations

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

_PURE_EDU_QUERY_RE = re.compile(
    r"\b(?:jelaskan\s+perbedaan|apa\s+itu|apa\s+pengertian|definisi|cara\s+hitung|rumus|"
    r"bunga\s+majemuk|compound\s+interest|hitung\s+(?:dengan\s+presisi|matematika|bunga|cicilan|investasi)|"
    r"what\s+is\s+the\s+difference|explain\s+what|how\s+to\s+calculate)\b",
    re.IGNORECASE,
)

_REPORT_OR_META_REF_RE = re.compile(
    r"\b(?:laporan|report|daily\s+desk|tearsheet|notifikasi|peringatan|alert|pesan\s+sistem|"
    r"command|perintah|slash|fitur|kemampuan|kapabilitas|blok|block|kotak|box|range\s+area|"
    r"warna|hijau|merah|legenda|legend|apa\s+arti|arti\s+dari|maksud(?:nya|\s+dari)|"
    r"what\s+does\b.*\bmean|what\s+is\s+(?:that|this|quant\s+tearsheet))\b",
    re.IGNORECASE,
)

_INTERNAL_WRAPPER_BLOCK_RES: Tuple[re.Pattern[str], ...] = (
    re.compile(r"<volatile_overlay>[\s\S]*?</volatile_overlay>", re.IGNORECASE),
    re.compile(
        r"<epistemic_verification_and_stopping_rubric>[\s\S]*?</epistemic_verification_and_stopping_rubric>",
        re.IGNORECASE,
    ),
    re.compile(r"<context_snapshot>[\s\S]*?</context_snapshot>", re.IGNORECASE),
    re.compile(r"<loaded_tool_schemas[^>]*>[\s\S]*?</loaded_tool_schemas>", re.IGNORECASE),
    re.compile(r"<system-reminder[^>]*>[\s\S]*?</system-reminder>", re.IGNORECASE),
    re.compile(r"<user_memory_notes[^>]*>[\s\S]*?</user_memory_notes>", re.IGNORECASE),
    re.compile(r"<agent_memory_notes[^>]*>[\s\S]*?</agent_memory_notes>", re.IGNORECASE),
    re.compile(r"<recent_system_outbound[^>]*>[\s\S]*?</recent_system_outbound>", re.IGNORECASE),
    re.compile(r"<replied_message_context[^>]*>[\s\S]*?</replied_message_context>", re.IGNORECASE),
    re.compile(r"\[SESSION PLAN\][\s\S]*?\n---\n", re.IGNORECASE),
    re.compile(r"\[SYSTEM MANDATE\][\s\S]*$", re.IGNORECASE),
    re.compile(r"\[OPERATOR STEERING GUIDANCE\]:[\s\S]*?\n\n", re.IGNORECASE),
)

_SYNTHETIC_USER_MSG_PREFIXES: Tuple[str, ...] = (
    "[GROUNDING VERIFICATION GUARD]",
    "[COMPACT SELF-VERIFICATION GUARD]",
    "[CRITICAL TODO AUDIT]",
    "[SYSTEM GRACE SUBMISSION TURN]",
    "[ANTI-SLOP QUALITY GATE",
    "[Visual tool output attached",
    "[FOLLOW-UP",
    "[System:",
    "<system-reminder",
    "<loaded_tool_schemas",
)

_TRUSTED_OUTBOUND_BLOCK_RE = re.compile(
    r"<(?:recent_system_outbound|replied_message_context)[^>]*>([\s\S]*?)</(?:recent_system_outbound|replied_message_context)>",
    re.IGNORECASE,
)
_OUTBOUND_ANCHOR_NUM_RE = re.compile(r"(?<![A-Za-z0-9_/.:#])\$?(\d{1,3}(?:,\d{3})+(?:\.\d{1,5})?|\d+(?:\.\d{1,5})?)")


_SYNTHETIC_USER_MSG_PREFIXES_LOWER: Tuple[str, ...] = tuple(p.lower() for p in _SYNTHETIC_USER_MSG_PREFIXES)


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


def strip_internal_prompt_wrappers(text: str) -> str:
    """Remove internal prompt wrappers, volatile overlays, and rubrics before NLP routing/audits."""
    cleaned = text or ""
    for pat in _INTERNAL_WRAPPER_BLOCK_RES:
        cleaned = pat.sub(" ", cleaned)
    return re.sub(r"\n{3,}", "\n\n", cleaned).strip()


def is_synthetic_harness_user_message(text: str) -> bool:
    """Return True when a user-role message was injected internally by the agent harness."""
    return str(text or "").lstrip().lower().startswith(_SYNTHETIC_USER_MSG_PREFIXES_LOWER)


def extract_trusted_outbound_anchors(raw_user_text: str) -> List[float]:
    """Extract verified numeric anchors from injected `<recent_system_outbound>` or `<replied_message_context>`."""
    if not raw_user_text:
        return []
    nums: List[float] = []
    for blk_match in _TRUSTED_OUTBOUND_BLOCK_RE.finditer(raw_user_text):
        blk = blk_match.group(1)
        for m in _OUTBOUND_ANCHOR_NUM_RE.finditer(blk[:12000]):
            v = float(m.group(1).replace(",", ""))
            if _is_valid_price(v):
                nums.append(v)
    return sorted(set(round(v, 5) for v in nums))


def extract_requested_symbols(
    user_text: str,
    *,
    prior_messages: Optional[Sequence[Dict[str, Any]]] = None,
    extra_symbols: Optional[Iterable[str]] = None,
) -> List[str]:
    """Extract explicitly requested market symbols (plus colloquial aliases and single-turn pronoun carry-over)."""
    known = _build_known_symbols(extra_symbols)
    cleaned_user = strip_internal_prompt_wrappers(user_text or "")
    # Strip negated symbol clauses (e.g. "jangan bahas US500 saja!") before scanning
    positive_user = _NEGATED_SYMBOL_CLAUSE_RE.sub(" ", cleaned_user)
    found = _scan_text_for_symbols(positive_user, known)
    if found:
        return found
    if _PURE_EDU_QUERY_RE.search(cleaned_user) or _REPORT_OR_META_REF_RE.search(cleaned_user):
        return []
    if prior_messages and _FOLLOWUP_PRONOUN_RE.search(cleaned_user):
        for msg in reversed(prior_messages):
            if str(msg.get("role", "")).lower() != "user":
                continue
            content = msg.get("content")
            if not isinstance(content, str) or is_synthetic_harness_user_message(content):
                continue
            prev_clean = _NEGATED_SYMBOL_CLAUSE_RE.sub(" ", strip_internal_prompt_wrappers(content))
            if not prev_clean:
                continue
            prev_syms = _scan_text_for_symbols(prev_clean, known)
            return prev_syms[:2] if prev_syms else []
    return []


__all__ = [
    "_BASE_KNOWN_SYMBOLS",
    "_OUTBOUND_ANCHOR_NUM_RE",
    "_PURE_EDU_QUERY_RE",
    "_REPORT_OR_META_REF_RE",
    "_build_known_symbols",
    "_scan_text_for_symbols",
    "extract_requested_symbols",
    "extract_trusted_outbound_anchors",
    "is_synthetic_harness_user_message",
    "strip_internal_prompt_wrappers",
]
