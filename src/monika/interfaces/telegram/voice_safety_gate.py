"""
Deterministic Voice Safety Gate for Telegram Trading Commands.
Extracts structured trade parameters (Action, Symbol, Lots, SL, TP) from transcribed voice text.
Enforces that voice commands NEVER execute immediately; they MUST produce an interactive
Approval Card requiring explicit operator confirmation before MT5 dispatch.
"""

import asyncio
from collections.abc import Mapping
import logging
import re
from dataclasses import dataclass
from typing import Any, Optional

logger = logging.getLogger("TradingAgent.VoiceSafetyGate")

_SYMBOL_ALIASES = {
    "gold": "XAUUSD",
    "emas": "XAUUSD",
    "silver": "XAGUSD",
    "perak": "XAGUSD",
    "bitcoin": "BTCUSD",
    "btc": "BTCUSD",
    "euro": "EURUSD",
    "fiber": "EURUSD",
    "guppy": "GBPJPY",
    "cable": "GBPUSD",
    "pound": "GBPUSD",
    "yen": "USDJPY",
    "usdjpy": "USDJPY",
    "gbpusd": "GBPUSD",
    "eurusd": "EURUSD",
    "xauusd": "XAUUSD",
    "btcusd": "BTCUSD",
    "oil": "XBRUSD",
    "brent": "XBRUSD",
    "crude": "XTIUSD",
}


@dataclass
class VoiceTradeProposal:
    is_trade_command: bool
    action: Optional[str] = None  # "BUY", "SELL", "CLOSE"
    symbol: Optional[str] = None
    lots: Optional[float] = None
    stop_loss: Optional[float] = None
    take_profit: Optional[float] = None
    raw_transcript: str = ""
    error: Optional[str] = None


class VoiceSafetyGate:
    """Safely parses voice transcripts and converts trade requests into interactive approval cards."""

    @staticmethod
    def _extract_symbol_from_text(text: str) -> Optional[str]:
        low = text.lower()
        for alias, canon in _SYMBOL_ALIASES.items():
            if re.search(rf"\b{alias}\b", low):
                return canon
        sym_match = re.search(r"\b([a-z]{6})\b", low)
        if sym_match:
            candidate = sym_match.group(1).upper()
            if candidate in (
                "EURUSD",
                "GBPUSD",
                "USDJPY",
                "XAUUSD",
                "BTCUSD",
                "AUDUSD",
                "NZDUSD",
                "USDCAD",
                "USDCHF",
            ):
                return candidate
        return None

    @classmethod
    def _extract_symbol_for_action(cls, transcript: str, action: str) -> Optional[str]:
        """Prefer symbol in clause matching the active non-negated action (e.g., 'jangan buy gold, close eurusd')."""
        verb_map = {
            "BUY": r"(?:buy|beli|long)",
            "SELL": r"(?:sell|jual|short)",
            "CLOSE": r"(?:close|tutup|liquidate)",
            "MODIFY": r"(?:modify|ubah|geser|adjust)",
        }
        verb_pat = verb_map.get(action.upper(), "")
        if verb_pat:
            clause_match = re.search(rf"\b{verb_pat}\b[^,.;!?]*", transcript, re.IGNORECASE)
            if clause_match:
                sym_in_clause = cls._extract_symbol_from_text(clause_match.group(0))
                if sym_in_clause:
                    return sym_in_clause
        return cls._extract_symbol_from_text(transcript)

    @staticmethod
    def extract_trade_intent(transcript: str, strict: bool = True) -> VoiceTradeProposal:
        text = transcript.lower().strip()

        # Intercept emergency/risk control commands FIRST so they can never slip through to LLM
        if re.search(
            r"\b(kill(?:\s+switch)?|emergency\s+(?:halt|stop|kill|close)|halt\s+trading|darurat|pause(?:\s+trading)?|jeda(?:\s+trading)?|resume(?:\s+trading)?|close\s*all|tutup\s+semua|override(?:\s+risk)?|trailing)\b",
            text,
        ):
            return VoiceTradeProposal(
                is_trade_command=True,
                action="CONTROL_BLOCKED",
                raw_transcript=transcript,
                error=(
                    "Perintah kendali darurat/risiko via suara diblokir demi keamanan. "
                    "Gunakan perintah teks resmi (/kill, /pause, /resume, /override, /trailing)."
                ),
            )

        # Analytical questions must NEVER be misclassified as imperative execution commands
        if (
            text.endswith("?")
            or re.search(
                r"^\s*(?:should|would|could|can|do|does|is|are|apa|apakah|bagaimana|gimana|sebaiknya|menurutmu)\b",
                text,
            )
            or re.search(
                r"\b(should\s+i|sebaiknya\s+(?:saya|aku)|haruskah)\s+(?:buy|beli|sell|jual|close|tutup)\b", text
            )
        ):
            return VoiceTradeProposal(is_trade_command=False, raw_transcript=transcript)

        # Check action
        action = None
        if re.search(r"\b(buy|beli|long)\b", text):
            action = "BUY"
        elif re.search(r"\b(sell|jual|short)\b", text):
            action = "SELL"
        elif re.search(r"\b(close|tutup|liquidate)\b", text):
            action = "CLOSE"

        if not action:
            return VoiceTradeProposal(is_trade_command=False, raw_transcript=transcript)

        # Check symbol
        symbol = VoiceSafetyGate._extract_symbol_from_text(text)

        # Check lots / volume (requires explicit 'lot' or 'volume' keyword to avoid capturing price levels)
        lots = None
        lot_match = re.search(
            r"(?:volume\s*)?(\d+(?:[.,]\d+)?)\s*(?:lot|lots|volume)\b|(?:volume\s+)(\d+(?:[.,]\d+)?)", text
        )
        if lot_match:
            val_str = ""
            try:
                val_str = lot_match.group(1) or lot_match.group(2)
                parsed = float(val_str.replace(",", "."))
                if 0.01 <= parsed <= 100.0:
                    lots = parsed
            except ValueError as exc:
                logger.debug("Voice safety gate invalid lots %r: %s", val_str, exc)

        # Check SL and TP if mentioned
        sl = None
        tp = None
        sl_match = re.search(r"(?:sl|stop loss|cut loss)\s*(?:di|at|pada)?\s*(\d+(?:[.,]\d+)?)", text)
        if sl_match:
            try:
                sl = float(sl_match.group(1).replace(",", "."))
            except ValueError as exc:
                logger.debug("Voice safety gate invalid SL %r: %s", sl_match.group(1), exc)

        tp_match = re.search(r"(?:tp|take profit|target)\s*(?:di|at|pada)?\s*(\d+(?:[.,]\d+)?)", text)
        if tp_match:
            try:
                tp = float(tp_match.group(1).replace(",", "."))
            except ValueError as exc:
                logger.debug("Voice safety gate invalid TP %r: %s", tp_match.group(1), exc)

        if not symbol:
            return VoiceTradeProposal(
                is_trade_command=True,
                action=action,
                raw_transcript=transcript,
                error="Simbol aset tidak terdeteksi dari perintah suara.",
            )

        if not lots and action != "CLOSE":
            # Always fail closed for BUY/SELL when explicit valid lot size is missing
            return VoiceTradeProposal(
                is_trade_command=True,
                action=action,
                symbol=symbol,
                raw_transcript=transcript,
                error="Volume lot tidak terdeteksi atau tidak valid dari perintah suara. Wajib sebutkan jumlah lot secara eksplisit (contoh: 0.05 lot).",
            )

        return VoiceTradeProposal(
            is_trade_command=True,
            action=action,
            symbol=symbol,
            lots=lots,
            stop_loss=sl,
            take_profit=tp,
            raw_transcript=transcript,
        )

    @classmethod
    async def aextract_trade_intent(
        cls,
        transcript: str,
        *,
        strict: bool = True,
        audio_bytes: bytes | None = None,
        mime_type: str = "audio/ogg",
        decision_client: Any = None,
        settings: Mapping[str, Any] | None = None,
        timeout_seconds: float = 6.0,
    ) -> VoiceTradeProposal:
        """Hybrid immutable deterministic CONTROL_BLOCKED + EN/ID semantic Decision VoiceSafetyGate (#8)."""
        import base64

        det = cls.extract_trade_intent(transcript, strict=strict)
        if det.action == "CONTROL_BLOCKED":
            return det

        from monika.core.primitives.decision_primitives import (
            Choice,
            Noul,
            extract_binary_prob,
            normalize_decisions_questions,
        )
        from monika.domain.ports.runtime_ports import resolve_native_decision_client

        dec_client = resolve_native_decision_client(
            settings=settings,
            primary_client=decision_client,
            gateway_role="decision_chat_intent",
            task_role="decision_chat_intent",
        )
        if dec_client is None:
            return det

        questions = normalize_decisions_questions(
            {
                "voice_intent": Choice(
                    instructions=(
                        "Classify the operator's voice message (English or Bahasa Indonesia): does it contain at least "
                        "one active imperative command to execute/modify a trade NOW, vs analysis/negation/hypothetical?"
                    ),
                    criteria={
                        "TRADE_ORDER": (
                            "Contains an active imperative BUY, SELL, CLOSE, or MODIFY trade instruction to execute now "
                            "(even if another part of the sentence negates a different order)."
                        ),
                        "ANALYTICAL_OR_NON_ORDER": (
                            "Analytical question, full negation ('jangan buy'/'do not close'), past reflection, or conditional future what-if."
                        ),
                    },
                ),
                "active_action": Choice(
                    instructions="If `voice_intent` is TRADE_ORDER, what is the active un-negated command?",
                    criteria={
                        "BUY": "Open/enter BUY or LONG position",
                        "SELL": "Open/enter SELL or SHORT position",
                        "CLOSE": "Close/exit existing position",
                        "MODIFY": "Modify SL/TP or pending order",
                        "NONE": "No active imperative trade command",
                    },
                ),
                "is_negated_or_hypothetical": Noul(
                    instructions="Is the entire trading phrase negated ('jangan'/'do not'), conditional, or purely hypothetical/analytical?"
                ),
            },
            allow_indeterminate=False,
        )

        tg_cfg = settings.get("telegram") if isinstance(settings, Mapping) else None
        native_audio = (
            bool(tg_cfg.get("voice_native_audio_triage_enabled", False)) if isinstance(tg_cfg, Mapping) else False
        )
        if native_audio and audio_bytes and getattr(dec_client, "supports_vision", False) is True:
            state: Any = [
                {
                    "type": "text",
                    "text": f"Transcript: {transcript}\nAnalyze speech tone AND transcript for active vs negated trade command.",
                },
                {
                    "type": "audio",
                    "data": base64.b64encode(bytes(audio_bytes)).decode("ascii"),
                    "mime_type": mime_type or "audio/ogg",
                },
            ]
        else:
            state = {"transcript": transcript, "language": "EN+ID"}

        try:
            async with asyncio.timeout(timeout_seconds):
                res = await dec_client.classify_json(
                    prompt="",
                    state=state,
                    decision_questions=questions,
                    task_role="decision_chat_intent",
                )
        except asyncio.CancelledError:
            raise
        except Exception as exc:
            logger.debug("Semantic VoiceSafetyGate fallback to deterministic parser: %s", exc)
            return det

        if not isinstance(res, Mapping) or not res:
            return det

        v_intent = str(res.get("voice_intent") or "").strip().upper()
        act_action = str(res.get("active_action") or "").strip().upper()
        p_neg = extract_binary_prob(res, "is_negated_or_hypothetical")
        if (
            v_intent == "ANALYTICAL_OR_NON_ORDER"
            or act_action == "NONE"
            or (p_neg is not None and p_neg >= 0.55 and act_action == "NONE")
        ):
            return VoiceTradeProposal(is_trade_command=False, raw_transcript=transcript)

        if v_intent == "TRADE_ORDER" and act_action in ("BUY", "SELL", "CLOSE", "MODIFY"):
            resolved_sym = cls._extract_symbol_for_action(transcript, act_action) or det.symbol
            eff_error: Optional[str] = None
            if not resolved_sym:
                eff_error = "Simbol aset tidak terdeteksi dari perintah suara."
            elif not det.lots and act_action in ("BUY", "SELL"):
                eff_error = "Volume lot tidak terdeteksi atau tidak valid dari perintah suara. Wajib sebutkan jumlah lot secara eksplisit (contoh: 0.05 lot)."
            return VoiceTradeProposal(
                is_trade_command=True,
                action=act_action,
                symbol=resolved_sym,
                lots=det.lots,
                stop_loss=det.stop_loss,
                take_profit=det.take_profit,
                raw_transcript=transcript,
                error=eff_error,
            )
        return det
