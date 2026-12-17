# ==============================================================================
# File: database/fts5_cjk.py
# ==============================================================================

"""
FTS5 Full-Text Search with CJK/Multilingual Bigram Tokenizer and Fail-Open Fallback.
Supports both unified `session_wal_entries` and legacy `session_messages` tables.
"""

from __future__ import annotations

from contextlib import contextmanager
import logging
import re
import sqlite3
from typing import Any, Dict, Iterator, List, Optional, Tuple

from monika.infrastructure.database.sql_identifiers import validate_sql_identifier

logger = logging.getLogger("TradingAgent.Database.Fts5Cjk")

_CJK_REGEX = re.compile(r"[\u4e00-\u9fff\u3400-\u4dbf\u3040-\u309f\u30a0-\u30ff\uac00-\ud7af]")
_FTS5_SPECIAL_CHARS = re.compile(r'["*^():\-+?{}[\]~]')
_ALLOWED_SOURCE_TABLES = frozenset({"session_wal_entries", "session_messages"})


def sanitize_fts5_term(term: str) -> str:
    """Strip special FTS5 query characters to prevent syntax errors."""
    cleaned = _FTS5_SPECIAL_CHARS.sub(" ", term)
    return " ".join(cleaned.split())


def tokenize_cjk_bigram(text: str) -> str:
    """Extract 2-char CJK bigrams while preserving whitespace-delimited Latin/alphanumeric tokens."""
    if not text:
        return ""

    tokens: List[str] = []
    current_latin: List[str] = []
    cjk_buffer: List[str] = []

    def flush_latin() -> None:
        if current_latin:
            tokens.append("".join(current_latin))
            current_latin.clear()

    def flush_cjk() -> None:
        if cjk_buffer:
            chars = cjk_buffer
            if len(chars) == 1:
                tokens.append(chars[0])
            else:
                for i in range(len(chars) - 1):
                    tokens.append(chars[i] + chars[i + 1])
            cjk_buffer.clear()

    for ch in text:
        if _CJK_REGEX.match(ch):
            flush_latin()
            cjk_buffer.append(ch)
        elif ch.isalnum() or ch in "_-.:":
            flush_cjk()
            current_latin.append(ch)
        else:
            flush_latin()
            flush_cjk()

    flush_latin()
    flush_cjk()
    return " ".join(tokens)


class Fts5SessionSearch:
    """Manages FTS5 virtual table for session messages with SQL LIKE fail-open fallback."""

    def __init__(self, conn: Any) -> None:
        raw_drv = getattr(conn, "driver_connection", conn)
        self.conn = raw_drv
        if hasattr(self.conn, "row_factory"):
            self.conn.row_factory = sqlite3.Row
        self._source_table, self._id_col = self._detect_source_table()
        self._init_fts()

    @contextmanager
    def _tx(self) -> Iterator[None]:
        try:
            yield
            self.conn.commit()
        except Exception:
            try:
                self.conn.rollback()
            except Exception as exc:
                logger.debug("[Fts5SessionSearch] Rollback skipped: %s", exc)
            raise

    def _detect_source_table(self) -> Tuple[str, str]:
        try:
            rows = self.conn.execute(
                "SELECT name FROM sqlite_master WHERE type='table' AND name IN ('session_wal_entries', 'session_messages');"
            ).fetchall()
            found = {str(r[0]) for r in rows}
            if "session_wal_entries" in found:
                return validate_sql_identifier("session_wal_entries", allowed=_ALLOWED_SOURCE_TABLES), "id"
        except Exception as exc:
            logger.debug("[Fts5SessionSearch] Source table detection fallback: %s", exc)
        return validate_sql_identifier("session_messages", allowed=_ALLOWED_SOURCE_TABLES), "row_id"

    def _init_fts(self) -> None:
        try:
            with self._tx():
                self.conn.execute(
                    """
                    CREATE VIRTUAL TABLE IF NOT EXISTS session_messages_fts USING fts5(
                        row_id UNINDEXED,
                        session_id UNINDEXED,
                        role UNINDEXED,
                        search_tokens,
                        tokenize='unicode61'
                    );
                    """
                )
                self.conn.execute("DROP TRIGGER IF EXISTS trg_session_messages_fts_ad;")
                self.conn.execute("DROP TRIGGER IF EXISTS trg_session_messages_fts_ai;")
                self.conn.execute("DROP TRIGGER IF EXISTS trg_session_messages_fts_au;")
                if self._source_table == "session_wal_entries":
                    self.conn.execute(
                        """
                        CREATE TRIGGER trg_session_messages_fts_ad AFTER DELETE ON session_wal_entries
                        WHEN old.entry_kind = 'message'
                        BEGIN
                            DELETE FROM session_messages_fts WHERE row_id = old.id;
                        END;
                        """
                    )
                    self.conn.execute(
                        """
                        CREATE TRIGGER trg_session_messages_fts_ai AFTER INSERT ON session_wal_entries
                        WHEN new.entry_kind = 'message' AND (new.active IS NULL OR new.active = 1)
                        BEGIN
                            INSERT INTO session_messages_fts(row_id, session_id, role, search_tokens)
                            VALUES (new.id, new.session_id, COALESCE(new.role, ''), substr(COALESCE(new.content, ''), 1, 8192));
                        END;
                        """
                    )
                    self.conn.execute(
                        """
                        CREATE TRIGGER trg_session_messages_fts_au AFTER UPDATE ON session_wal_entries
                        WHEN old.entry_kind = 'message' OR new.entry_kind = 'message'
                        BEGIN
                            DELETE FROM session_messages_fts WHERE row_id = old.id;
                            INSERT INTO session_messages_fts(row_id, session_id, role, search_tokens)
                            SELECT new.id, new.session_id, COALESCE(new.role, ''), substr(COALESCE(new.content, ''), 1, 8192)
                            WHERE new.entry_kind = 'message' AND (new.active IS NULL OR new.active = 1);
                        END;
                        """
                    )
                else:
                    self.conn.execute(
                        """
                        CREATE TRIGGER trg_session_messages_fts_ad AFTER DELETE ON session_messages BEGIN
                            DELETE FROM session_messages_fts WHERE row_id = old.row_id;
                        END;
                        """
                    )
                    self.conn.execute(
                        """
                        CREATE TRIGGER trg_session_messages_fts_ai AFTER INSERT ON session_messages
                        WHEN new.active IS NULL OR new.active = 1
                        BEGIN
                            INSERT INTO session_messages_fts(row_id, session_id, role, search_tokens)
                            VALUES (new.row_id, new.session_id, new.role, substr(new.content, 1, 8192));
                        END;
                        """
                    )
                    self.conn.execute(
                        """
                        CREATE TRIGGER trg_session_messages_fts_au AFTER UPDATE ON session_messages BEGIN
                            DELETE FROM session_messages_fts WHERE row_id = old.row_id;
                            INSERT INTO session_messages_fts(row_id, session_id, role, search_tokens)
                            SELECT new.row_id, new.session_id, new.role, substr(new.content, 1, 8192)
                            WHERE new.active IS NULL OR new.active = 1;
                        END;
                        """
                    )
        except sqlite3.OperationalError as e:
            logger.warning(f"[Fts5SessionSearch] FTS5 virtual table init failed: {e}. Will rely on LIKE fallback.")

    def index_message(self, row_id: int, session_id: str, role: str, content: str) -> None:
        truncated_content = content[:8192] if content else ""
        tokens = tokenize_cjk_bigram(truncated_content)
        try:
            with self._tx():
                self.conn.execute("DELETE FROM session_messages_fts WHERE row_id = ?;", (row_id,))
                self.conn.execute(
                    """
                    INSERT INTO session_messages_fts (row_id, session_id, role, search_tokens)
                    VALUES (?, ?, ?, ?);
                    """,
                    (row_id, session_id, role, tokens),
                )
        except sqlite3.OperationalError as e:
            logger.debug(f"[Fts5SessionSearch] Failed to index row {row_id} in FTS5: {e}")

    def reindex_all_messages(self) -> int:
        count = 0
        tbl = validate_sql_identifier(self._source_table, allowed=_ALLOWED_SOURCE_TABLES)
        id_col = validate_sql_identifier(self._id_col)
        kind_filter = "entry_kind = 'message' AND " if tbl == "session_wal_entries" else ""
        try:
            cursor = self.conn.execute(
                f"SELECT {id_col} AS row_id, session_id, role, content FROM {tbl} "
                f"WHERE {kind_filter}(active IS NULL OR active = 1);"
            )
            rows = cursor.fetchall()
            with self._tx():
                self.conn.execute("DELETE FROM session_messages_fts;")
                for r in rows:
                    truncated = r["content"][:8192] if r["content"] else ""
                    tokens = tokenize_cjk_bigram(truncated)
                    self.conn.execute(
                        """
                        INSERT INTO session_messages_fts (row_id, session_id, role, search_tokens)
                        VALUES (?, ?, ?, ?);
                        """,
                        (r["row_id"], r["session_id"], r["role"], tokens),
                    )
                    count += 1
        except Exception as e:
            logger.error(f"[Fts5SessionSearch] Reindex failed: {e}")
        return count

    def search(
        self,
        query: str,
        session_id: Optional[str] = None,
        limit: int = 10,
    ) -> List[Dict[str, Any]]:
        raw_query = query.strip()
        if not raw_query:
            return []

        search_tokens = tokenize_cjk_bigram(query)
        if not search_tokens.strip():
            return []

        tbl = validate_sql_identifier(self._source_table, allowed=_ALLOWED_SOURCE_TABLES)
        id_col = validate_sql_identifier(self._id_col)
        try:
            terms = [sanitize_fts5_term(t) for t in search_tokens.split() if t]
            terms = [t for t in terms if t]
            if not terms:
                return self._fallback_like_search(raw_query, session_id, limit)

            fts_query = " AND ".join(f'"{t}"*' for t in terms)
            kind_guard = "m.entry_kind = 'message' AND " if tbl == "session_wal_entries" else ""
            sql = f"""
                SELECT f.row_id, f.session_id, f.role, f.rank
                FROM session_messages_fts AS f
                LEFT JOIN {tbl} AS m ON m.{id_col} = f.row_id
                WHERE f.session_messages_fts MATCH ?
                  AND (m.{id_col} IS NULL OR ({kind_guard}(m.active IS NULL OR m.active = 1)))
            """
            params: List[Any] = [fts_query]
            if session_id:
                sql += " AND f.session_id = ?"
                params.append(session_id)
            sql += " ORDER BY f.rank LIMIT ?"
            params.append(limit)

            cursor = self.conn.execute(sql, params)
            return [
                {
                    "row_id": r["row_id"],
                    "session_id": r["session_id"],
                    "role": r["role"],
                    "rank": float(r["rank"]) if r["rank"] is not None else 0.0,
                    "engine": "fts5",
                }
                for r in cursor.fetchall()
            ]
        except sqlite3.OperationalError as err:
            logger.warning(f"[Fts5SessionSearch] FTS5 query failed ('{query}'): {err}. Degrading to LIKE fallback.")
            return self._fallback_like_search(raw_query, session_id, limit)

    def _fallback_like_search(
        self,
        raw_query: str,
        session_id: Optional[str] = None,
        limit: int = 10,
    ) -> List[Dict[str, Any]]:
        words = raw_query.split()
        if not words:
            return []

        tbl = validate_sql_identifier(self._source_table, allowed=_ALLOWED_SOURCE_TABLES)
        id_col = validate_sql_identifier(self._id_col)
        like_clauses = ["content LIKE ?"] * len(words)
        where_expr = " AND ".join(like_clauses)
        params: List[Any] = [f"%{w}%" for w in words]
        kind_guard = "entry_kind = 'message' AND " if tbl == "session_wal_entries" else ""

        sql = f"""
            SELECT {id_col} AS row_id, session_id, role
            FROM {tbl}
            WHERE {kind_guard}{where_expr} AND (active IS NULL OR active = 1)
        """
        if session_id:
            sql += " AND session_id = ?"
            params.append(session_id)
        sql += f" ORDER BY {id_col} DESC LIMIT ?"
        params.append(limit)

        try:
            cursor = self.conn.execute(sql, params)
            return [
                {
                    "row_id": r["row_id"],
                    "session_id": r["session_id"],
                    "role": r["role"],
                    "rank": 0.0,
                    "engine": "like_fallback",
                }
                for r in cursor.fetchall()
            ]
        except Exception as e:
            logger.error(f"[Fts5SessionSearch] Fallback LIKE search also failed: {e}")
            return []
