"""
PostgreSQL Unified Historical Session and Precedent Search Engine.

Retrieves past cycle decisions, debate outcomes, and reflections directly from
PostgreSQL database (Single Source of Truth) without SQLite dual-write overhead.
"""

import logging
import math
import re
from datetime import datetime, timezone
from types import SimpleNamespace
from typing import Any, Dict, List, Optional

from monika.domain.ports.memory_store_port import get_memory_store_port
from monika.domain.ports.runtime_ports import generate_gemini_embedding, get_db_session_scope

logger = logging.getLogger("TradingAgent.SessionSearch")


class SessionSearchEngine:
    """Provides semantic, keyword, and recency-based precedent search directly against PostgreSQL."""

    def __init__(self, db_path: Optional[str] = None):
        # db_path kept for backward compatibility with existing constructors/tests
        self.db_path = db_path
        self._has_pgvector: Optional[bool] = None

    def _is_postgres_session(self, session: Any) -> bool:
        """Check if active session connects to a PostgreSQL backend."""
        mem_port = get_memory_store_port(session)
        return mem_port.is_postgres_session() if mem_port is not None else False

    async def _detect_pgvector(self, session: Any) -> bool:
        """Auto-detect if PostgreSQL has the pgvector extension active."""
        if self._has_pgvector is not None:
            return self._has_pgvector
        mem_port = get_memory_store_port(session)
        self._has_pgvector = await mem_port.detect_pgvector() if mem_port is not None else False
        return self._has_pgvector

    @staticmethod
    def compute_cosine_similarity(vec_a: List[float], vec_b: List[float]) -> float:
        """Compute cosine similarity between two dense vectors using NumPy SIMD."""
        if not vec_a or not vec_b or len(vec_a) != len(vec_b):
            return 0.0
        import numpy as np

        a = np.array(vec_a, dtype=np.float32)
        b = np.array(vec_b, dtype=np.float32)
        denom = (np.linalg.norm(a) * np.linalg.norm(b)) + 1e-9
        return float(np.dot(a, b) / denom)

    async def get_symbol_precedents(
        self,
        symbol: str,
        limit: int = 3,
        session: Optional[Any] = None,
        regime: Optional[str] = None,
        as_of: Optional[datetime] = None,
    ) -> List[Dict[str, Any]]:
        """
        Retrieves most recent decisive analysis sessions (real executions and what-ifs)
        directly from PostgreSQL decision_reflections table, prioritized by regime alignment when provided.
        Supports point-in-time safety via as_of parameter.
        """
        if not symbol or not symbol.strip():
            return []

        clean_sym = symbol.strip().upper()

        if session is not None:
            return await self._execute_symbol_precedents(session, clean_sym, limit, regime=regime, as_of=as_of)

        try:
            async with get_db_session_scope() as s:
                return await self._execute_symbol_precedents(s, clean_sym, limit, regime=regime, as_of=as_of)
        except Exception as e:
            logger.warning(f"[PostgreSQL] get_symbol_precedents error for {clean_sym}: {e}")
            return []

    async def _execute_symbol_precedents(
        self,
        session: Any,
        clean_sym: str,
        limit: int,
        regime: Optional[str] = None,
        as_of: Optional[datetime] = None,
    ) -> List[Dict[str, Any]]:
        try:
            mem_port = get_memory_store_port(session)
            raw_rows = (
                await mem_port.query_symbol_precedents(clean_sym, limit, regime=regime, as_of=as_of)
                if mem_port is not None
                else []
            )
            rows = [SimpleNamespace(**r) for r in raw_rows]
            results: List[Dict[str, Any]] = []
            for r in rows:
                pnl_val = None
                pnl_unit = "USD"
                if r.outcome_pnl_usd is not None:
                    pnl_val = float(r.outcome_pnl_usd)
                    pnl_unit = "USD"
                elif r.is_paper_whatif and r.whatif_hypothetical_pnl_pips is not None:
                    pnl_val = float(r.whatif_hypothetical_pnl_pips)
                    pnl_unit = "pips"

                stage_val = "whatif" if r.is_paper_whatif else "execution"
                content_text = r.rationale_summary or f"Decision {r.decision} for {clean_sym}"
                if r.exit_reason:
                    content_text += f" | Outcome: {r.exit_reason}"
                if r.alpha_lesson or r.reflection_text:
                    ref_text = r.alpha_lesson or r.reflection_text or ""
                    content_text += f" | Reflection: {ref_text[:100]}"

                ts_str = r.created_at.isoformat() if r.created_at else datetime.now(timezone.utc).isoformat()
                results.append(
                    {
                        "session_id": str(r.id),
                        "symbol": r.symbol.upper(),
                        "timestamp": ts_str,
                        "stage": stage_val,
                        "decision": r.decision.upper(),
                        "confidence": float(r.confidence or 0.0),
                        "confluence_score": int(r.confluence_score or 0),
                        "content": content_text,
                        "pnl": pnl_val,
                        "pnl_unit": pnl_unit,
                    }
                )
            return results
        except Exception as e:
            logger.warning(f"[PostgreSQL] _execute_symbol_precedents query error: {e}")
            return []

    async def search(
        self,
        query: str,
        limit: int = 5,
        session: Optional[Any] = None,
        query_vector: Optional[List[float]] = None,
        as_of: Optional[datetime] = None,
    ) -> List[Dict[str, Any]]:
        """Searches past sessions matching query string directly in PostgreSQL with optional point-in-time safety."""
        if not query or not query.strip():
            return []

        clean_query = query.strip()

        if session is not None:
            return await self._execute_search(session, clean_query, limit, query_vector=query_vector, as_of=as_of)

        try:
            async with get_db_session_scope() as s:
                return await self._execute_search(s, clean_query, limit, query_vector=query_vector, as_of=as_of)
        except Exception as e:
            logger.warning(f"[PostgreSQL] search error for '{query}': {e}")
            return []

    async def _execute_search(
        self,
        session: Any,
        query: str,
        limit: int,
        query_vector: Optional[List[float]] = None,
        as_of: Optional[datetime] = None,
    ) -> List[Dict[str, Any]]:
        try:
            mem_port = get_memory_store_port(session)
            if not query_vector:
                try:
                    query_vector = await generate_gemini_embedding(
                        query,
                        purpose="query",
                        task_label="search result",
                    )
                except Exception:
                    query_vector = None

            raw_res = (
                await mem_port.query_search_sparse_and_dense(query, limit, query_vector=query_vector, as_of=as_of)
                if mem_port is not None
                else {"sparse": [], "dense": []}
            )
            sparse_rows = [SimpleNamespace(**r) for r in raw_res.get("sparse", [])]

            if not query_vector:
                return [self._format_reflection(r) for r in sparse_rows[:limit]]

            all_dense = [SimpleNamespace(**r) for r in raw_res.get("dense", [])]
            has_pgv = await self._detect_pgvector(session)
            if has_pgv or not all_dense:
                dense_rows = all_dense[: limit * 2]
            else:
                import numpy as np

                q_vec = np.array(query_vector, dtype=np.float32)
                q_norm = np.linalg.norm(q_vec) + 1e-9
                doc_vecs = []
                valid_docs = []
                for doc in all_dense:
                    if doc.embedding and isinstance(doc.embedding, (list, tuple)):
                        doc_vecs.append(doc.embedding)
                        valid_docs.append(doc)
                if doc_vecs:
                    d_mat = np.array(doc_vecs, dtype=np.float32)
                    d_norms = np.linalg.norm(d_mat, axis=1) + 1e-9
                    sims = np.dot(d_mat, q_vec) / (d_norms * q_norm)
                    top_idx = np.argsort(-sims)[: limit * 2]
                    dense_rows = [valid_docs[i] for i in top_idx]
                else:
                    dense_rows = []

            # Reciprocal Rank Fusion (RRF, k=60)
            rrf_scores: Dict[int, float] = {}
            row_map: Dict[int, Any] = {}
            k = 60

            for rank, r in enumerate(sparse_rows):
                rrf_scores[r.id] = rrf_scores.get(r.id, 0.0) + (1.0 / (k + rank + 1))
                row_map[r.id] = r

            for rank, r in enumerate(dense_rows):
                rrf_scores[r.id] = rrf_scores.get(r.id, 0.0) + (1.0 / (k + rank + 1))
                row_map[r.id] = r

            ranked_ids = sorted(rrf_scores.keys(), key=lambda rid: rrf_scores[rid], reverse=True)[:limit]
            return [self._format_reflection(row_map[rid]) for rid in ranked_ids]

        except Exception as e:
            logger.warning(f"[PostgreSQL] _execute_search error: {e}")
            return []

    def _format_reflection(self, r: Any) -> Dict[str, Any]:
        pnl_val = None
        pnl_unit = "USD"
        if r.outcome_pnl_usd is not None:
            pnl_val = float(r.outcome_pnl_usd)
            pnl_unit = "USD"
        elif r.is_paper_whatif and r.whatif_hypothetical_pnl_pips is not None:
            pnl_val = float(r.whatif_hypothetical_pnl_pips)
            pnl_unit = "pips"

        stage_val = "whatif" if r.is_paper_whatif else "execution"
        content_text = r.rationale_summary or f"Decision {r.decision} for {r.symbol}"
        if r.exit_reason:
            content_text += f" | Outcome: {r.exit_reason}"
        if r.alpha_lesson or r.reflection_text:
            ref_text = r.alpha_lesson or r.reflection_text or ""
            content_text += f" | Reflection: {ref_text}"
        if r.specific_lesson:
            content_text += f" | Lesson: {r.specific_lesson}"

        ts_str = r.created_at.isoformat() if r.created_at else datetime.now(timezone.utc).isoformat()
        return {
            "session_id": str(r.id),
            "symbol": r.symbol.upper(),
            "timestamp": ts_str,
            "stage": stage_val,
            "decision": r.decision.upper(),
            "confidence": float(r.confidence or 0.0),
            "confluence_score": int(r.confluence_score or 0),
            "content": content_text,
            "specific_lesson": r.specific_lesson,
            "next_trade_adjustment": r.next_trade_adjustment,
            "lesson_tags": r.lesson_tags,
            "alpha_lesson": r.alpha_lesson,
            "pnl": pnl_val,
            "pnl_unit": pnl_unit,
        }

    async def hybrid_search(
        self,
        query: str,
        symbol: Optional[str] = None,
        query_vector: Optional[List[float]] = None,
        limit: int = 5,
        session: Optional[Any] = None,
        as_of: Optional[datetime] = None,
    ) -> List[Dict[str, Any]]:
        """
        Executes hybrid semantic search combining BM25 keyword matching and
        dense vector cosine similarity via Reciprocal Rank Fusion.
        Supports point-in-time anti-lookahead protection via as_of.
        """
        q = query
        if symbol:
            q = f"{symbol} {query}".strip()
        return await self.search(q, limit=limit, session=session, query_vector=query_vector, as_of=as_of)

    def index_session(self, *args, **kwargs):
        """No-op kept for backwards compatibility. Delegates to index_reflection if Any is provided."""
        if args and hasattr(args[0], "get_bind"):
            return self.index_reflection(*args, **kwargs)
        return True

    def update_session_outcome(self, *args, **kwargs) -> Any:
        """No-op kept for backwards compatibility. Delegates to update_reflection_outcome if Any is provided."""
        if args and hasattr(args[0], "get_bind"):
            return self.update_reflection_outcome(*args, **kwargs)
        return True

    def compute_precedent_hybrid_score(
        self,
        reflection: Any,
        current_regime: Optional[str] = None,
        setup_tokens: Optional[set[str]] = None,
        now: Optional[datetime] = None,
    ) -> Dict[str, float]:
        """
        SOTA Phase 4: Hybrid Multi-Factor Precedent Scoring.
        Formula: 0.40 * regime + 0.30 * keyword + 0.20 * outcome + 0.10 * recency
        """
        if now is None:
            now = datetime.now(timezone.utc)

        # 1. Regime Score (0.40 weight)
        regime_score = 0.10
        if current_regime and str(current_regime).strip():
            c_reg = str(current_regime).lower()
            text_corpus = f"{reflection.reflection_text or ''} {reflection.rationale_summary or ''}".lower()
            if c_reg in text_corpus:
                regime_score = 1.0
            else:
                toks = [t.strip() for t in c_reg.replace("|", ",").split(",") if len(t.strip()) >= 3]
                if toks and any(t in text_corpus for t in toks):
                    regime_score = 0.50

        # 2. Keyword Relevance Score (0.30 weight)
        keyword_score = 0.10
        if setup_tokens:
            doc_text = f"{reflection.symbol} {reflection.decision} {reflection.rationale_summary or ''} {reflection.alpha_lesson or ''}".lower()
            doc_tokens = set(re.findall(r"\b[a-zA-Z0-9_-]{3,}\b", doc_text))
            if doc_tokens and setup_tokens:
                overlap = len(setup_tokens & doc_tokens)
                keyword_score = min(1.0, float(overlap) / max(1.0, len(setup_tokens)))

        # 3. Outcome Quality Score (0.20 weight)
        outcome_score = 0.30
        if reflection.was_profitable is True or (
            reflection.outcome_pnl_usd is not None and reflection.outcome_pnl_usd > 0
        ):
            outcome_score = 1.0
        elif reflection.was_profitable is False or (
            reflection.outcome_pnl_usd is not None and reflection.outcome_pnl_usd < 0
        ):
            outcome_score = 0.10
        elif reflection.process_was_sound:
            outcome_score = 0.70

        # 4. Recency Score (0.10 weight with exponential decay)
        recency_score = 0.50
        if reflection.created_at:
            ref_dt = reflection.created_at
            if ref_dt.tzinfo is None:
                ref_dt = ref_dt.replace(tzinfo=timezone.utc)
            days_ago = max(0.0, (now - ref_dt).total_seconds() / 86400.0)
            recency_score = math.exp(-days_ago / 30.0)  # Halves every ~21 days

        composite = 0.40 * regime_score + 0.30 * keyword_score + 0.20 * outcome_score + 0.10 * recency_score

        return {
            "composite": round(composite, 4),
            "regime_score": round(regime_score, 4),
            "keyword_score": round(keyword_score, 4),
            "outcome_score": round(outcome_score, 4),
            "recency_score": round(recency_score, 4),
        }

    async def get_symbol_precedents_hybrid(
        self,
        symbol: str,
        current_regime: Optional[str] = None,
        setup_text: Optional[str] = None,
        limit: int = 3,
        session: Optional[Any] = None,
        query_vector: Optional[List[float]] = None,
        as_of: Optional[datetime] = None,
    ) -> List[Dict[str, Any]]:
        """
        SOTA Phase 4 & Phase 2: Retrieves and re-ranks symbol precedents using multi-factor
        hybrid scoring combined with dense vector cosine similarity via Reciprocal Rank Fusion (RRF):
        0.40 * Regime + 0.30 * Keyword + 0.20 * Outcome + 0.10 * Recency + Dense Vector RRF.
        Supports point-in-time safety via as_of parameter.
        """
        if not symbol or not symbol.strip():
            return []

        clean_sym = symbol.strip().upper()

        if session is not None:
            return await self._execute_symbol_precedents_hybrid(
                session,
                clean_sym,
                current_regime=current_regime,
                setup_text=setup_text,
                limit=limit,
                query_vector=query_vector,
                as_of=as_of,
            )

        try:
            async with get_db_session_scope() as s:
                return await self._execute_symbol_precedents_hybrid(
                    s,
                    clean_sym,
                    current_regime=current_regime,
                    setup_text=setup_text,
                    limit=limit,
                    query_vector=query_vector,
                    as_of=as_of,
                )
        except Exception as e:
            logger.warning(f"[PostgreSQL] get_symbol_precedents_hybrid error for {clean_sym}: {e}")
            return []

    async def _execute_symbol_precedents_hybrid(
        self,
        session: Any,
        clean_sym: str,
        current_regime: Optional[str] = None,
        setup_text: Optional[str] = None,
        limit: int = 3,
        query_vector: Optional[List[float]] = None,
        as_of: Optional[datetime] = None,
    ) -> List[Dict[str, Any]]:
        try:
            mem_port = get_memory_store_port(session)
            raw_cands = (
                await mem_port.query_symbol_precedents_candidates(clean_sym, query_vector=query_vector, as_of=as_of)
                if mem_port is not None
                else {"candidates": [], "pgv_dense": []}
            )
            candidates = [SimpleNamespace(**r) for r in raw_cands.get("candidates", [])]
            if not candidates:
                return []

            setup_tokens = None
            if setup_text and setup_text.strip():
                raw_words = re.findall(r"\b[a-zA-Z0-9_-]{3,}\b", setup_text.lower())
                stopwords = {"the", "and", "for", "with", "this", "that", "trade", "price", "entry"}
                setup_tokens = {w for w in raw_words if w not in stopwords}

            now = as_of if as_of is not None else datetime.now(timezone.utc)
            if now.tzinfo is None:
                now = now.replace(tzinfo=timezone.utc)

            # 1. Multi-factor heuristic scoring
            heuristic_ranks = []
            for r in candidates:
                scores = self.compute_precedent_hybrid_score(
                    reflection=r, current_regime=current_regime, setup_tokens=setup_tokens, now=now
                )
                heuristic_ranks.append((r, scores))
            heuristic_ranks.sort(key=lambda item: item[1]["composite"], reverse=True)

            # 2. Dense vector ranking if query_vector provided
            dense_ranks = [SimpleNamespace(**r) for r in raw_cands.get("pgv_dense", [])]
            if query_vector and not dense_ranks:
                # Vectorized batch cosine similarity across embedded candidates
                q_len = len(query_vector)
                valid_cands = [
                    r
                    for r in candidates
                    if r.embedding and isinstance(r.embedding, (list, tuple)) and len(r.embedding) == q_len
                ]
                if valid_cands:
                    import numpy as np

                    q_vec = np.asarray(query_vector, dtype=np.float32)
                    mat = np.asarray([r.embedding for r in valid_cands], dtype=np.float32)
                    denom = (np.linalg.norm(mat, axis=1) * np.linalg.norm(q_vec)) + 1e-9
                    sims = (mat @ q_vec) / denom
                    order = np.argsort(-sims, kind="stable")
                    dense_ranks = [valid_cands[int(idx)] for idx in order]

            # 3. Reciprocal Rank Fusion (RRF, k=60)
            if query_vector and dense_ranks:
                k = 60
                rrf_scores: Dict[int, float] = {}
                row_map: Dict[int, Any] = {r.id: r for r in candidates}
                for r in dense_ranks:
                    row_map[r.id] = r
                for rank, (r, _) in enumerate(heuristic_ranks):
                    rrf_scores[r.id] = rrf_scores.get(r.id, 0.0) + (1.0 / (k + rank + 1))
                for rank, r in enumerate(dense_ranks):
                    rrf_scores[r.id] = rrf_scores.get(r.id, 0.0) + (1.0 / (k + rank + 1))

                heuristic_map = {cand.id: sc for cand, sc in heuristic_ranks}
                ranked_ids = sorted(rrf_scores.keys(), key=lambda rid: rrf_scores[rid], reverse=True)
                scored = []
                for rid in ranked_ids:
                    r = row_map[rid]
                    h_score = heuristic_map.get(rid)
                    if not h_score:
                        h_score = self.compute_precedent_hybrid_score(
                            r, current_regime=current_regime, setup_tokens=setup_tokens, now=now
                        )
                    formatted = self._format_reflection(r)
                    formatted["hybrid_scores"] = h_score
                    formatted["composite_score"] = h_score["composite"]
                    formatted["rrf_score"] = round(rrf_scores[rid], 6)
                    scored.append(formatted)
                return scored[:limit]

            # If no dense vector ranking needed, return pure multi-factor ranked
            scored = []
            for r, scores in heuristic_ranks:
                formatted = self._format_reflection(r)
                formatted["hybrid_scores"] = scores
                formatted["composite_score"] = scores["composite"]
                scored.append(formatted)

            return scored[:limit]
        except Exception as e:
            logger.warning(f"[PostgreSQL] _execute_symbol_precedents_hybrid error: {e}")
            return []

    async def index_reflection(self, session: Any, reflection_id: int, custom_text: Optional[str] = None) -> bool:
        """
        Indexes or re-indexes a DecisionReflection record for PostgreSQL Full-Text Search.
        Computes search_vector from reflection text, rationale, lessons, and metadata.
        """
        mem_port = get_memory_store_port(session)
        return (
            await mem_port.index_reflection_fts(reflection_id, custom_text=custom_text)
            if mem_port is not None
            else False
        )

    async def update_reflection_outcome(self, session: Any, reflection_id: int, outcome_data: Dict[str, Any]) -> bool:
        """
        Updates trade reflection outcome and re-indexes the search vector.
        """
        mem_port = get_memory_store_port(session)
        return (
            await mem_port.update_reflection_outcome_db(reflection_id, outcome_data) if mem_port is not None else False
        )
