"""
Canonical Application Use-Case: Agent Activity Log Memory Compression.
Compresses aged ActivityLog rows (>7 days) in bounded chunks and archives/purges
ONLY categories whose LLM summarization succeeded (fail-closed).
"""

from __future__ import annotations

import asyncio
from datetime import datetime, timedelta, timezone
import logging
from typing import Dict, List, Optional, Tuple

from sqlalchemy import delete, select, update
from sqlalchemy.ext.asyncio import AsyncSession

from monika.infrastructure.database.models import ActivityLog
from monika.infrastructure.providers.llm_factory import get_client_for_task

logger = logging.getLogger("TradingAgent.MemoryCompressor")

DEFAULT_CHUNK_CHAR_LIMIT = 12_000
DEFAULT_LLM_TIMEOUT_SECONDS = 60.0


def _chunk_descriptions(descriptions: List[str], max_chars: int = DEFAULT_CHUNK_CHAR_LIMIT) -> List[str]:
    """Split log descriptions into size-bounded text chunks to prevent context overflow."""
    chunks: List[str] = []
    current_lines: List[str] = []
    current_chars = 0

    for desc in descriptions:
        text = str(desc or "").strip()
        if not text:
            continue
        if len(text) > max_chars:
            text = text[: max_chars - 3] + "..."
        line_cost = len(text) + 1
        if current_lines and current_chars + line_cost > max_chars:
            chunks.append("\n".join(current_lines))
            current_lines = [text]
            current_chars = line_cost
        else:
            current_lines.append(text)
            current_chars += line_cost

    if current_lines:
        chunks.append("\n".join(current_lines))
    return chunks


async def compress_agent_memory(session: AsyncSession, settings: Optional[dict] = None) -> None:
    """Compress ActivityLog entries older than 7 days in bounded chunks.

    Only archives or deletes logs belonging to categories whose summarization succeeded.
    """
    try:
        now = datetime.now(timezone.utc)
        cutoff = now - timedelta(days=7)

        query = (
            select(ActivityLog)
            .where(
                ActivityLog.timestamp < cutoff,
                ActivityLog.category != "compressed_memory",
                ActivityLog.category != "archived_activity_log",
            )
            .order_by(ActivityLog.category, ActivityLog.timestamp)
        )

        result = await session.execute(query)
        logs = result.scalars().all()

        if not logs:
            logger.info("No old logs found to compress.")
            return

        grouped_logs: Dict[str, Tuple[List[int], List[str]]] = {}
        for log in logs:
            cat = str(log.category or "general")
            ids, descs = grouped_logs.setdefault(cat, ([], []))
            if getattr(log, "id", None) is not None:
                ids.append(int(log.id))
            descs.append(str(log.description or ""))

        logger.info(f"Compressing {len(logs)} old logs across {len(grouped_logs)} categories...")

        resolved_settings = settings or {}
        client = get_client_for_task("summarizer", resolved_settings)
        succeeded_ids: List[int] = []
        succeeded_categories: List[str] = []

        for category, (log_ids, descriptions) in grouped_logs.items():
            chunks = _chunk_descriptions(descriptions)
            if not chunks:
                continue

            sys_prompt = (
                "You are an AI assistant specialized in compressing log data. "
                "Summarize the key lessons and events from these logs. Be concise and keep actionable insights."
            )
            chunk_summaries: List[str] = []
            category_failed = False

            for idx, raw_chunk in enumerate(chunks, start=1):
                user_msg = f"Category: {category} (part {idx}/{len(chunks)})\nLogs:\n{raw_chunk}"
                try:
                    async with asyncio.timeout(DEFAULT_LLM_TIMEOUT_SECONDS):
                        if hasattr(client, "generate_content"):
                            summary = await client.generate_content(
                                system_prompt=sys_prompt, user_message=user_msg, temperature=0.1
                            )
                        else:
                            summary = await client.generate_text(
                                user_prompt=user_msg, system_prompt=sys_prompt, temperature=0.1
                            )
                except Exception as llm_err:
                    logger.warning(f"LLM summarization failed for category '{category}' chunk {idx}: {llm_err}")
                    category_failed = True
                    break

                if not summary or not str(summary).strip():
                    logger.warning(
                        f"Empty summary for category '{category}' chunk {idx}; aborting archive for category."
                    )
                    category_failed = True
                    break
                chunk_summaries.append(str(summary).strip())

            if category_failed or not chunk_summaries:
                continue

            merged_summary = "\n".join(chunk_summaries)
            compressed_log = ActivityLog(
                description=f"Compressed Memory ({category}):\n{merged_summary}",
                category="compressed_memory",
                actor="memory_compressor",
            )
            session.add(compressed_log)
            succeeded_categories.append(category)
            succeeded_ids.extend(log_ids)

        if not succeeded_categories:
            logger.warning("No memory categories succeeded summarization; skipping archive/purge.")
            return

        delete_raw = bool(resolved_settings.get("memory", {}).get("delete_raw_logs", False))
        base_filter = [
            ActivityLog.timestamp < cutoff,
            ActivityLog.category != "compressed_memory",
            ActivityLog.category != "archived_activity_log",
        ]
        if succeeded_ids:
            base_filter.append(ActivityLog.id.in_(succeeded_ids))
        else:
            base_filter.append(ActivityLog.category.in_(succeeded_categories))

        if delete_raw:
            await session.execute(delete(ActivityLog).where(*base_filter))
            logger.info(f"Compressed and purged raw logs for {len(succeeded_categories)} categories.")
        else:
            await session.execute(update(ActivityLog).where(*base_filter).values(category="archived_activity_log"))
            logger.info(f"Compressed and archived raw logs for {len(succeeded_categories)} categories.")

        await session.commit()

    except Exception as e:
        logger.error(f"Error compressing memory: {e}")
        await session.rollback()


__all__ = ["compress_agent_memory", "_chunk_descriptions"]
