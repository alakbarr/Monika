# ==============================================================================
# File: analysis/calculators/universal_cb_differ.py
# ==============================================================================

"""
Universal Central Bank Document Redline Diffing Engine (Async).
Performs sentence-level and phrase-level differential analysis between consecutive
monetary policy statements, minutes, and communications (Fed, ECB, BoE, BoJ).
Calculates Net Hawkish/Dovish Tone Shift (-1.0 to +1.0).
"""

import difflib
import json
import logging
import re
from datetime import datetime, timedelta, timezone
from typing import Any, Dict, List, Optional, Tuple

from monika.core.primitives import clock
from monika.domain.ports.macro_data_port import get_macro_data_port

logger = logging.getLogger("TradingAgent.UniversalCentralBankDiffer")


class _DefaultCBRouter:
    """Default no-op router adapter that can be mocked or replaced."""

    def __init__(self, session: Any = None):
        self.session = session

    async def ensure_cb_document_available(self, **kwargs: Any) -> None:
        pass


class UniversalCentralBankDiffer:
    """Institutional central bank statement and minutes redline comparison engine."""

    def __init__(self, session: Any, router: Optional[Any] = None):
        self.session = session
        self.router = router if router is not None else _DefaultCBRouter(session)

    async def diff_cb_documents(
        self,
        bank: str = "FED",
        doc_type: Optional[str] = None,
        current_date: Optional[datetime] = None,
        previous_date: Optional[datetime] = None,
    ) -> Dict[str, Any]:
        """
        Extracts consecutive documents and performs sentence-level redline diffing.
        Answers: What changed in the monetary statement/minutes compared to the previous meeting?
        """
        import monika.core.primitives.clock as clock

        eff_current = current_date or clock.now()
        bank_clean = bank.strip().upper() if bank else "FED"
        macro = get_macro_data_port(self.session)
        if not doc_type:
            # Auto-detect latest available doc_type for this bank (point-in-time)
            latest_docs = (
                await macro.get_central_bank_documents(bank=bank_clean, doc_type=None, limit=1, as_of=eff_current)
                if macro is not None
                else []
            )
            detected_type = latest_docs[0].get("doc_type") if latest_docs else None
            doc_clean = detected_type.strip().upper() if detected_type else "STATEMENT"
        else:
            doc_clean = doc_type.strip().upper()

        # Ensure documents are available via JIT if router configured
        if self.router is not None and not clock.is_simulated():
            await self.router.ensure_cb_document_available(bank=bank_clean, doc_type=doc_clean)

        docs = (
            await macro.get_central_bank_documents(bank=bank_clean, doc_type=doc_clean, limit=2, as_of=eff_current)
            if macro is not None
            else []
        )
        if previous_date is not None and docs and macro is not None:
            prev_docs = await macro.get_central_bank_documents(
                bank=bank_clean, doc_type=doc_clean, limit=1, as_of=previous_date
            )
            if prev_docs:
                docs = [docs[0], prev_docs[0]]

        if not docs:
            return {
                "status": "error",
                "message": f"No {bank_clean} {doc_clean} found in repository.",
            }

        curr_doc = docs[0]
        if len(docs) < 2:
            return {
                "status": "insufficient_history",
                "bank": bank_clean,
                "doc_type": doc_clean,
                "message": f"Only 1 meeting document found for {bank_clean} {doc_clean}. At least 2 documents are required for genuine redline diffing.",
                "current_meeting": {
                    "title": curr_doc["title"],
                    "date": curr_doc["meeting_date"].strftime("%Y-%m-%d"),
                    "tone_score": curr_doc.get("hawkish_dovish_score") or 0.0,
                },
                "monetary_tone_shift": {
                    "delta_score": 0.0,
                    "label": "NO_PREVIOUS_DOC",
                    "summary": "Insufficient historical documents to compute redline sentence differences.",
                },
                "redline_modifications": {
                    "key_additions": [],
                    "key_deletions": [],
                    "unchanged_count": 0,
                },
            }

        def _extract_paras(doc: Dict[str, Any]) -> List[str]:
            p_json = doc.get("paragraphs_json")
            if isinstance(p_json, list):
                return p_json
            if isinstance(p_json, str):
                try:
                    parsed = json.loads(p_json)
                    if isinstance(parsed, list):
                        return parsed
                except Exception as exc:
                    logger.debug("UniversalCentralBankDiffer structured paragraphs JSON parse skipped: %s", exc)
            full_text = doc.get("full_text") or doc.get("raw_text") or ""
            if full_text:
                return full_text.split("\n\n")
            return []

        prev_doc = docs[1]
        prev_paras = _extract_paras(prev_doc)
        prev_title = prev_doc["title"]
        prev_date_str = prev_doc["meeting_date"].strftime("%Y-%m-%d")
        prev_score = prev_doc.get("hawkish_dovish_score") or 0.0

        curr_paras = _extract_paras(curr_doc)
        curr_score = curr_doc.get("hawkish_dovish_score") or 0.0

        # Run sentence diffing
        diff_res = self._compute_sentence_diff(prev_paras, curr_paras)

        tone_shift = round(curr_score - prev_score, 3)
        if tone_shift < -0.1:
            shift_label = "DOVISH_PIVOT"
            shift_summary = f"{bank_clean} shifted noticeably dovish compared to prior meeting (Score: {prev_score:+.2f} -> {curr_score:+.2f})."
        elif tone_shift > 0.1:
            shift_label = "HAWKISH_TIGHTENING"
            shift_summary = f"{bank_clean} adopted firmer hawkish language compared to prior meeting (Score: {prev_score:+.2f} -> {curr_score:+.2f})."
        else:
            shift_label = "NEUTRAL_STATUS_QUO"
            shift_summary = (
                f"{bank_clean} preserved monetary policy stance virtually unchanged with minimal linguistic alteration."
            )

        return {
            "status": "success",
            "bank": bank_clean,
            "doc_type": doc_clean,
            "current_meeting": {
                "title": curr_doc["title"],
                "date": curr_doc["meeting_date"].strftime("%Y-%m-%d"),
                "tone_score": curr_score,
            },
            "previous_meeting": {
                "title": prev_title,
                "date": prev_date_str,
                "tone_score": prev_score,
            },
            "monetary_tone_shift": {
                "classification": shift_label,
                "delta_score": tone_shift,
                "summary": shift_summary,
            },
            "redline_modifications": {
                "total_additions": len(diff_res["additions"]),
                "total_deletions": len(diff_res["deletions"]),
                "key_additions": diff_res["additions"][:5],
                "key_deletions": diff_res["deletions"][:5],
            },
        }

    def _compute_sentence_diff(self, old_paras: List[str], new_paras: List[str]) -> Dict[str, List[str]]:
        """Splits into sentences and extracts additions and deletions."""
        old_sentences = self._to_sentences(old_paras)
        new_sentences = self._to_sentences(new_paras)

        matcher = difflib.SequenceMatcher(None, old_sentences, new_sentences)
        additions = []
        deletions = []

        for tag, i1, i2, j1, j2 in matcher.get_opcodes():
            if tag in ("replace", "insert"):
                for s in new_sentences[j1:j2]:
                    if len(s.strip()) > 25:
                        additions.append(f"+ [NEW] {s.strip()}")
            if tag in ("replace", "delete"):
                for s in old_sentences[i1:i2]:
                    if len(s.strip()) > 25:
                        deletions.append(f"- [REMOVED] {s.strip()}")

        return {"additions": additions, "deletions": deletions}

    def _to_sentences(self, paras: List[str]) -> List[str]:
        sentences = []
        for p in paras:
            for s in re.split(r"(?<=[.!?])\s+", p):
                s_clean = s.strip()
                if s_clean:
                    sentences.append(s_clean)
        return sentences
