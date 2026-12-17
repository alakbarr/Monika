"""
Trade Stop Gates for Trading Agent Harness.
Evaluates agent conclusions when LLM attempts to stop without tool calls.
Enforces the Verification Invariant: any directional trade recommendation
MUST be backed by verified risk/sizing evidence from VerificationEvidenceLedger.
"""

import logging
import re
from dataclasses import dataclass
from typing import Optional

from monika.application.agent.harness.verification_evidence_ledger import VerificationEvidenceLedger

logger = logging.getLogger("TradingAgent.Harness.TradeStopGate")

# Patterns indicating an explicit trade order proposal
_TRADE_PROPOSAL_PATTERNS = [
    re.compile(r'["\']action["\']\s*:\s*["\'](BUY|SELL|LONG|SHORT)["\']', re.IGNORECASE),
    re.compile(r'["\']direction["\']\s*:\s*["\'](BUY|SELL|LONG|SHORT)["\']', re.IGNORECASE),
    re.compile(
        r"\b(RECOMMEND|EXECUTE|PROPOSE|ORDER|REKOMENDASI|SARAN|KEPUTUSAN)\s*:\s*(BUY|SELL|LONG|SHORT|BELI|JUAL)\b",
        re.IGNORECASE,
    ),
    re.compile(r"\b(OPEN|ENTER|BUKA\s+POSISI)\s+(BUY|SELL|LONG|SHORT|BELI|JUAL)(?:\s+POSITION)?\b", re.IGNORECASE),
    re.compile(r"\bDECISION\s*:\s*(BUY|SELL|BELI|JUAL)\b", re.IGNORECASE),
]

_WAIT_PATTERNS = [
    re.compile(r'["\']action["\']\s*:\s*["\'](WAIT|HOLD|NEUTRAL|PASS|NO_TRADE)["\']', re.IGNORECASE),
    re.compile(r"\b(DECISION|KEPUTUSAN)\s*:\s*(WAIT|HOLD|NEUTRAL|PASS|NO_TRADE|TAHAN|TUNGGU)\b", re.IGNORECASE),
    re.compile(
        r"\b(?:RECOMMEND(?:ATION)?|REKOMENDASI|SARAN)\s*:\s*(WAIT|HOLD|NEUTRAL|PASS|NO_TRADE|TAHAN|TUNGGU)\b",
        re.IGNORECASE,
    ),
]

_WHAT_IF_SECTION_RE = re.compile(
    r"(?:^|\n)\s*(?:#{1,4}\s*|\*{1,2})?(?:skenario\s+alternatif|alternative\s+what[- ]?if|what[- ]?if|counter[- ]?thesis|jika\s+gagal|risiko\s+berbalik)[^\n]*[\s\S]*?(?=\n#{1,4}\s|\Z)",
    re.IGNORECASE,
)


def _strip_hypothetical_what_if(text: str) -> str:
    return _WHAT_IF_SECTION_RE.sub("\n", text)


def _normalize_action_token(raw: str) -> str:
    tok = raw.strip().upper()
    return {
        "BUY": "BUY",
        "LONG": "BUY",
        "BELI": "BUY",
        "SELL": "SELL",
        "SHORT": "SELL",
        "JUAL": "SELL",
        "WAIT": "WAIT",
        "HOLD": "WAIT",
        "NEUTRAL": "WAIT",
        "PASS": "WAIT",
        "NO_TRADE": "WAIT",
        "TAHAN": "WAIT",
        "TUNGGU": "WAIT",
    }.get(tok, tok)


def _check_numeric_geometry(text: str, action: str) -> Optional[str]:
    ent_m = re.search(r"\b(?:entry|masuk|harga)\s*[:=]\s*([0-9]+(?:\.[0-9]+)?)", text, re.I)
    sl_m = re.search(r"\b(?:sl|stop[- ]?loss)\s*[:=]\s*([0-9]+(?:\.[0-9]+)?)", text, re.I)
    tp_m = re.search(r"\b(?:tp|tp1|take[- ]?profit)\s*[:=]\s*([0-9]+(?:\.[0-9]+)?)", text, re.I)
    if not (ent_m and sl_m and tp_m):
        return None
    entry = float(ent_m.group(1))
    sl = float(sl_m.group(1))
    tp = float(tp_m.group(1))
    if action == "BUY" and (sl >= entry or tp <= entry):
        return f"Invalid BUY geometry (SL={sl}, Entry={entry}, TP={tp}); require SL < Entry < TP."
    if action == "SELL" and (sl <= entry or tp >= entry):
        return f"Invalid SELL geometry (SL={sl}, Entry={entry}, TP={tp}); require TP < Entry < SL."
    return None


@dataclass
class TradeStopVerdict:
    should_stop: bool
    nudge_text: Optional[str] = None
    detected_action: Optional[str] = None
    detected_symbol: Optional[str] = None
    rejection_reason: Optional[str] = None


class TradeStopGate:
    """Evaluates whether an agent's conclusion meets verification evidence criteria."""

    @staticmethod
    def evaluate(
        text_content: str,
        ledger: VerificationEvidenceLedger,
        stage_name: str = "unknown",
        stage_symbol: Optional[str] = None,
    ) -> TradeStopVerdict:
        if not text_content:
            return TradeStopVerdict(should_stop=True)

        clean_text = _strip_hypothetical_what_if(text_content)

        # Check explicit WAIT / NO_TRADE first
        for pat in _WAIT_PATTERNS:
            if pat.search(clean_text):
                logger.debug(f"[{stage_name}][TradeStopGate] Detected WAIT/HOLD conclusion. Stop allowed.")
                return TradeStopVerdict(should_stop=True, detected_action="WAIT", detected_symbol=stage_symbol)

        # Check if text proposes a directional trade
        detected_action = None
        for pat in _TRADE_PROPOSAL_PATTERNS:
            match = pat.search(clean_text)
            if match:
                detected_action = _normalize_action_token(match.group(match.lastindex or 1))
                break

        if not detected_action:
            # No explicit trade proposal detected; allow clean stop
            return TradeStopVerdict(should_stop=True)

        geom_error = _check_numeric_geometry(clean_text, detected_action)
        if geom_error:
            return TradeStopVerdict(
                should_stop=False,
                nudge_text=f"[TRADE GEOMETRY GUARD]: {geom_error} Correct SL/Entry/TP before replying.",
                detected_action=detected_action,
                detected_symbol=stage_symbol,
                rejection_reason=geom_error,
            )

        target_symbol = stage_symbol or "the target asset"

        # Check if ledger has passing risk/sizing OR chat advisory grounding (for interactive chat)
        has_evidence = ledger.has_passed_evidence(stage_symbol)
        is_chat_stage = "chat" in stage_name.lower() or stage_name in ("tier_lite", "tier_medium", "tier_deep")
        if not has_evidence and is_chat_stage:
            has_evidence = ledger.has_general_evidence(category="chat_advisory_grounding", target=stage_symbol)
        if has_evidence:
            logger.info(
                f"[{stage_name}][TradeStopGate] Trade proposal ({detected_action} {target_symbol}) "
                f"has verified risk/sizing evidence. Stop allowed."
            )
            return TradeStopVerdict(
                should_stop=True,
                detected_action=detected_action,
                detected_symbol=stage_symbol,
            )

        # BLOCKED: Trade proposed without empirical verification
        logger.warning(
            f"[{stage_name}][TradeStopGate] Trade proposal ({detected_action} {target_symbol}) "
            f"BLOCKED: No passing verification evidence recorded in this turn."
        )

        nudge_text = (
            f"[TRADE VERIFICATION STOP GATE]: You recommended a directional {detected_action} trade for {target_symbol}, "
            f"but no passing RiskGate or PositionSize verification evidence was recorded in this cycle. "
            f"You MUST call a verification tool (`calculate_position_size` or `validate_risk_limits`) now with exact "
            f"entry, stop-loss, and take-profit parameters before concluding. Unverified trade signals cannot be executed."
        )

        return TradeStopVerdict(
            should_stop=False,
            nudge_text=nudge_text,
            detected_action=detected_action,
            detected_symbol=stage_symbol,
            rejection_reason="No passing risk/sizing verification evidence recorded in ledger",
        )
