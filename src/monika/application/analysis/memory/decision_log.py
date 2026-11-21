import logging
from datetime import datetime, timezone
from typing import Any, Dict, List, Optional

from monika.domain.ports.analysis_repository import get_analysis_data_port
from monika.domain.ports.memory_store_port import get_memory_store_port

logger = logging.getLogger(__name__)


class DecisionLogger:
    """Mencatat keputusan AI (Real dan Paper What-Ifs) ke tabel DecisionReflection."""

    @staticmethod
    async def log_decision(
        session: Any,
        analysis_id: int,
        symbol: str,
        decision: str,
        confidence: float,
        confluence_score: Optional[int],
        rationale: str,
        context_snapshot_id: Optional[str] = None,
        ssvp_cds_score: Optional[float] = None,
    ) -> Optional[int]:
        """Mencatat keputusan Real Trade yang akan/sedang dieksekusi."""
        try:
            mem_port = get_memory_store_port(session)
            if mem_port is None:
                return None
            new_id = await mem_port.create_decision_reflection(
                {
                    "analysis_id": analysis_id,
                    "symbol": symbol,
                    "decision": decision,
                    "confidence": confidence,
                    "confluence_score": confluence_score,
                    "rationale_summary": rationale,
                    "is_paper_whatif": False,
                    "status": "pending",
                    "context_snapshot_id": context_snapshot_id,
                    "context_cds_score": ssvp_cds_score,
                }
            )
            if new_id is not None:
                try:
                    from monika.application.analysis.memory.session_search import SessionSearchEngine

                    search_engine = SessionSearchEngine()
                    await search_engine.index_reflection(session, new_id)
                except Exception as idx_err:
                    logger.debug(f"[DecisionLog] FTS indexing error for reflection #{new_id}: {idx_err}")
            return new_id
        except Exception as e:
            logger.error(f"Gagal log decision (Real): {e}")
            await session.rollback()
            return None

    @staticmethod
    async def log_paper_whatif(
        session: Any,
        analysis_id: int,
        symbol: str,
        decision: str,
        confidence: float,
        confluence_score: Optional[int],
        rationale: str,
        reason: str,
        context_snapshot_id: Optional[str] = None,
        ssvp_cds_score: Optional[float] = None,
    ) -> Optional[int]:
        """Mencatat keputusan yang TIDAK dieksekusi (Paper What-If)."""
        try:
            ana_port = get_analysis_data_port(session)
            analysis = await ana_port.get_analysis_by_id(analysis_id) if ana_port is not None else None
            entry_price = analysis.get("price_at_analysis") if analysis else None

            reason_str = str(reason or "")
            safe_whatif_reason = reason_str[:50]
            full_notes = rationale or ""
            if len(reason_str) > 50:
                full_notes = (full_notes + f"\n[Full What-If Reason: {reason_str}]").strip()

            mem_port = get_memory_store_port(session)
            if mem_port is None:
                return None
            new_id = await mem_port.create_decision_reflection(
                {
                    "analysis_id": analysis_id,
                    "symbol": symbol,
                    "decision": decision,
                    "confidence": confidence,
                    "confluence_score": confluence_score,
                    "rationale_summary": full_notes,
                    "is_paper_whatif": True,
                    "whatif_reason": safe_whatif_reason,
                    "whatif_entry_price": entry_price,
                    "reflection_text": reason_str if len(reason_str) > 50 else None,
                    "status": "pending_whatif",
                    "context_snapshot_id": context_snapshot_id,
                    "context_cds_score": ssvp_cds_score,
                }
            )
            if new_id is not None:
                try:
                    from monika.application.analysis.memory.session_search import SessionSearchEngine

                    search_engine = SessionSearchEngine()
                    await search_engine.index_reflection(session, new_id)
                except Exception as idx_err:
                    logger.debug(f"[DecisionLog] FTS indexing error for whatif #{new_id}: {idx_err}")
            return new_id
        except Exception as e:
            logger.error(f"Gagal log decision (What-If): {e}")
            await session.rollback()
            return None

    @staticmethod
    async def get_recent_lessons(session: Any, symbol: str, limit: int = 3) -> Dict:
        """Mengambil refleksi/lessons terbaru untuk di-inject ke prompt. Real diprioritaskan."""
        try:
            mem_port = get_memory_store_port(session)
            rows = (
                await mem_port.get_recent_reflections(symbol=symbol, status="resolved", limit=limit * 4)
                if mem_port is not None
                else []
            )
            real_results = [r for r in rows if not r.get("is_paper_whatif")][:limit]
            whatif_results = [r for r in rows if r.get("is_paper_whatif")][:limit]

            return {
                "real_trades": [
                    {
                        "decision": r.get("decision"),
                        "confidence": r.get("confidence"),
                        "profitable": r.get("was_profitable"),
                        "process_was_sound": r.get("process_was_sound"),
                        "outcome_process_classification": r.get("outcome_process_classification"),
                        "reflection": r.get("reflection_text")
                        if not (r.get("process_was_sound") and not r.get("was_profitable"))
                        else "Loss occurred under sound process (normal market variance — maintain discipline, avoid ad-hoc curve fitting).",
                        "tags": r.get("lesson_tags"),
                        "next_adjustment": r.get("next_trade_adjustment")
                        if not (r.get("process_was_sound") and not r.get("was_profitable"))
                        else None,
                    }
                    for r in real_results
                ],
                "paper_whatifs": [
                    {
                        "decision": r.get("decision"),
                        "reason_rejected": r.get("whatif_reason"),
                        "direction_correct": r.get("whatif_direction_correct"),
                        "process_was_sound": r.get("process_was_sound"),
                        "outcome_process_classification": r.get("outcome_process_classification"),
                        "reflection": r.get("reflection_text"),
                        "tags": r.get("lesson_tags"),
                        "next_adjustment": r.get("next_trade_adjustment"),
                    }
                    for r in whatif_results
                ],
            }
        except Exception as e:
            logger.error(f"Gagal get lessons: {e}")
            return {"real_trades": [], "paper_whatifs": []}

    @staticmethod
    async def get_global_lessons(session: Any, exclude_symbol: str, limit: int = 3) -> list[dict]:
        import json

        HIGH_VALUE_TAGS = [
            "sl_too_tight",
            "premature_entry",
            "late_entry",
            "news_spike_sl_hit",
            "spread_widening_sl_hit",
            "tp_too_greedy",
        ]
        mem_port = get_memory_store_port(session)
        rows = (
            await mem_port.get_recent_reflections(symbol=None, status="resolved", limit=40)
            if mem_port is not None
            else []
        )
        out = []
        for r in rows:
            if r.get("symbol") == exclude_symbol or not r.get("lesson_tags"):
                continue
            try:
                tags = json.loads(r["lesson_tags"]) if r.get("lesson_tags") else []
            except Exception:
                tags = []
            if any(t in HIGH_VALUE_TAGS for t in tags):
                out.append(
                    {
                        "symbol": r.get("symbol"),
                        "tags": tags,
                        "lesson": r.get("specific_lesson") or r.get("reflection_text"),
                    }
                )
            if len(out) >= limit:
                break
        return out
