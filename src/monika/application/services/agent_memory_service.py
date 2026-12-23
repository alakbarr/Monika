# ==============================================================================
# File: application/services/agent_memory_service.py
# ==============================================================================

"""
Isolated Per-Agent Memory Service & Core Trading Memory Layers Reader.

Maintains a thread-safe in-memory read-through cache so synchronous
`PromptCompiler` calls inject per-agent `<agent_memory_notes read_only="true">`
into Block 3 (`user_message`) with zero KV-cache prefix breakage.
"""

from __future__ import annotations

import logging
import re
import threading
from typing import Any, Callable, Dict, Optional

from monika.core.container import resolve_port
from monika.core.paths import resolve_config_path
from monika.core.security.prompt_injection_scanner import PromptInjectionScanner
from monika.domain.agents.hierarchy import MONIKA_AGENT_ID, normalize_agent_id
from monika.domain.ports.agent_chat_store_port import AgentChatStorePort
from monika.domain.ports.agent_workspace_ports import AgentMemoryStorePort

logger = logging.getLogger("TradingAgent.Services.AgentMemory")

MAX_AGENT_MEMORY_CHARS = 4000
FORBIDDEN_MEMORY_KEYS: frozenset[str] = frozenset(
    {
        "event_blacklist",
        "risk_cap",
        "trading_hours",
        "chart_workspace",
        "max_risk_pct",
        "max_daily_drawdown",
        "paper_trading",
    }
)


class AgentMemoryValidationError(ValueError):
    """Raised when agent_id, key, or value violates memory isolation or security rules."""


def _memory_store() -> AgentMemoryStorePort:
    return resolve_port("agent_memory_store", AgentMemoryStorePort)


def _normalize_key(raw_key: str) -> str:
    cleaned = re.sub(r"[^a-zA-Z0-9_\-.]", "_", str(raw_key or "").strip().lower()).strip("_")
    return cleaned[:120]


def _normalize_category(raw_cat: Optional[str]) -> str:
    cleaned = re.sub(r"[^a-zA-Z0-9_\-.]", "_", str(raw_cat or "general").strip().lower()).strip("_")
    return (cleaned or "general")[:64]


class AgentMemoryService:
    """Per-agent isolated memory CRUD, read-through prompt cache, legacy migration, and core layers."""

    _lock = threading.Lock()
    _cache: dict[str, list[dict[str, object]]] = {}
    _snapshot_revision: int = 0

    @classmethod
    def get_snapshot_revision(cls) -> int:
        with cls._lock:
            return cls._snapshot_revision

    @classmethod
    def bump_snapshot_revision(cls) -> int:
        with cls._lock:
            cls._snapshot_revision += 1
            return cls._snapshot_revision

    @classmethod
    def clear_cache(cls) -> None:
        with cls._lock:
            cls._cache.clear()
            cls._snapshot_revision += 1

    @classmethod
    def _set_agent_cache(cls, agent_id: str, rows: list[dict[str, object]]) -> None:
        active = [dict(r) for r in rows if r.get("is_active", True)]
        with cls._lock:
            cls._cache[agent_id] = active
            cls._snapshot_revision += 1

    @classmethod
    def get_cached_memories(cls, agent_id: str) -> list[dict[str, object]]:
        norm = normalize_agent_id(agent_id)
        if norm is None:
            return []
        with cls._lock:
            return [dict(r) for r in cls._cache.get(norm, [])]

    @classmethod
    def format_agent_memory_notes(
        cls,
        agent_id: str,
        *,
        max_chars: int = 2000,
        query: Optional[str] = None,
    ) -> str:
        """
        Synchronously render cached per-agent memory notes for Block 3 user_message injection.

        Ranks active memories by lightweight lexical relevance (when ``query`` is provided) plus
        confidence so high-signal notes survive tight character budgets instead of blind FIFO.
        """
        norm = normalize_agent_id(agent_id)
        if norm is None:
            return ""
        rows = cls.get_cached_memories(norm)
        if not rows:
            return ""

        q_tokens = {tok for tok in re.findall(r"[a-z0-9_]+", (query or "").lower()) if len(tok) >= 3}
        if q_tokens:

            def _rank_key(row: dict[str, object]) -> tuple[int, float]:
                hay = f"{row.get('category', '')} {row.get('key', '')} {row.get('value', '')}".lower()
                overlap = sum(1 for tok in q_tokens if tok in hay)
                raw_conf = row.get("confidence", 1.0)
                conf_val = float(raw_conf) if isinstance(raw_conf, (int, float)) else 1.0
                return (overlap, conf_val)

            rows = sorted(rows, key=_rank_key, reverse=True)

        lines: list[str] = [f'<agent_memory_notes agent="{norm}" read_only="true">']
        used = len(lines[0])
        for row in rows:
            cat = str(row.get("category") or "general")
            key = str(row.get("key") or "")
            val = str(row.get("value") or "").strip()
            line = f"- [{cat}/{key}] {val}"
            if used + len(line) + 32 > max_chars:
                break
            lines.append(line)
            used += len(line) + 1
        lines.append("</agent_memory_notes>")
        return "\n".join(lines) if len(lines) > 2 else ""

    @classmethod
    async def warm_cache(
        cls,
        *,
        session_factory: Optional[Callable[[], Any]] = None,
    ) -> int:
        """Hydrate all active per-agent memories into the synchronous read-through cache."""
        rows = await _memory_store().list_all_active_memories(tx_opener=session_factory)
        grouped: dict[str, list[dict[str, object]]] = {}
        for row in rows:
            grouped.setdefault(str(row["agent_id"]), []).append(dict(row))
        with cls._lock:
            cls._cache = grouped
        return len(rows)

    @classmethod
    def require_valid_agent_id(cls, agent_id: str) -> str:
        norm = normalize_agent_id(agent_id)
        if norm is None:
            raise AgentMemoryValidationError(f"Unknown agent_id: {agent_id!r}")
        return norm

    @classmethod
    async def list_memories(
        cls,
        *,
        agent_id: str,
        include_inactive: bool = False,
        category: Optional[str] = None,
        session_factory: Optional[Callable[[], Any]] = None,
    ) -> list[dict[str, object]]:
        norm_agent = cls.require_valid_agent_id(agent_id)
        rows = await _memory_store().list_agent_memories(
            agent_id=norm_agent,
            include_inactive=include_inactive,
            category=category,
            tx_opener=session_factory,
        )
        if not include_inactive and category is None:
            cls._set_agent_cache(norm_agent, rows)
        return [dict(r) for r in rows]

    @classmethod
    async def _refresh_agent_cache(
        cls,
        agent_id: str,
        *,
        session_factory: Optional[Callable[[], Any]] = None,
    ) -> None:
        rows = await _memory_store().list_agent_memories(
            agent_id=agent_id,
            include_inactive=False,
            tx_opener=session_factory,
        )
        cls._set_agent_cache(agent_id, rows)

    @classmethod
    def _validate_content_and_key(cls, *, category: str, key: str, value: str) -> tuple[str, str, str]:
        norm_cat = _normalize_category(category)
        norm_key = _normalize_key(key)
        if not norm_key:
            raise AgentMemoryValidationError("Memory 'key' cannot be empty.")
        if norm_key in FORBIDDEN_MEMORY_KEYS or norm_cat in FORBIDDEN_MEMORY_KEYS:
            raise AgentMemoryValidationError(
                f"Forbidden memory category/key '{norm_cat}/{norm_key}' (protected risk/system namespace)."
            )
        clean_val = value.strip()
        if not clean_val:
            raise AgentMemoryValidationError("Memory 'value' cannot be empty.")
        if len(clean_val) > MAX_AGENT_MEMORY_CHARS:
            raise AgentMemoryValidationError(
                f"Memory value exceeds limit ({len(clean_val)} > {MAX_AGENT_MEMORY_CHARS} chars)."
            )
        scan = PromptInjectionScanner.scan(clean_val)
        if not scan.is_safe:
            raise AgentMemoryValidationError(
                f"Memory rejected by PromptInjectionScanner (score={scan.threat_score:.2f})."
            )
        return norm_cat, norm_key, clean_val

    @classmethod
    async def upsert_memory(
        cls,
        *,
        agent_id: str,
        category: str = "general",
        key: str,
        value: str,
        source: str = "user",
        confidence: float = 1.0,
        is_active: bool = True,
        session_factory: Optional[Callable[[], Any]] = None,
    ) -> dict[str, object]:
        norm_agent = cls.require_valid_agent_id(agent_id)
        norm_cat, norm_key, clean_val = cls._validate_content_and_key(category=category, key=key, value=value)
        saved = await _memory_store().upsert_agent_memory(
            agent_id=norm_agent,
            category=norm_cat,
            key=norm_key,
            value=clean_val,
            source=source.strip() or "user",
            confidence=max(0.0, min(1.0, float(confidence))),
            is_active=bool(is_active),
            tx_opener=session_factory,
        )
        await cls._refresh_agent_cache(norm_agent, session_factory=session_factory)
        return dict(saved)

    @classmethod
    async def update_memory(
        cls,
        *,
        agent_id: str,
        memory_id: int,
        value: Optional[str] = None,
        category: Optional[str] = None,
        key: Optional[str] = None,
        confidence: Optional[float] = None,
        is_active: Optional[bool] = None,
        session_factory: Optional[Callable[[], Any]] = None,
    ) -> Optional[dict[str, object]]:
        norm_agent = cls.require_valid_agent_id(agent_id)
        norm_cat: Optional[str] = None
        norm_key: Optional[str] = None
        clean_val: Optional[str] = None

        if category is not None:
            norm_cat = _normalize_category(category)
            if norm_cat in FORBIDDEN_MEMORY_KEYS:
                raise AgentMemoryValidationError(f"Forbidden memory category '{norm_cat}'.")
        if key is not None:
            norm_key = _normalize_key(key)
            if not norm_key or norm_key in FORBIDDEN_MEMORY_KEYS:
                raise AgentMemoryValidationError(f"Invalid or forbidden memory key '{key}'.")
        if value is not None:
            clean_val = value.strip()
            if not clean_val:
                raise AgentMemoryValidationError("Memory 'value' cannot be empty.")
            if len(clean_val) > MAX_AGENT_MEMORY_CHARS:
                raise AgentMemoryValidationError(
                    f"Memory value exceeds limit ({len(clean_val)} > {MAX_AGENT_MEMORY_CHARS} chars)."
                )
            scan = PromptInjectionScanner.scan(clean_val)
            if not scan.is_safe:
                raise AgentMemoryValidationError(
                    f"Memory rejected by PromptInjectionScanner (score={scan.threat_score:.2f})."
                )

        bounded_conf = max(0.0, min(1.0, float(confidence))) if confidence is not None else None
        updated = await _memory_store().update_agent_memory(
            memory_id=memory_id,
            agent_id=norm_agent,
            value=clean_val,
            category=norm_cat,
            key=norm_key,
            confidence=bounded_conf,
            is_active=is_active,
            tx_opener=session_factory,
        )
        if updated is not None:
            await cls._refresh_agent_cache(norm_agent, session_factory=session_factory)
        return dict(updated) if updated is not None else None

    @classmethod
    async def delete_memory(
        cls,
        *,
        agent_id: str,
        memory_id: int,
        session_factory: Optional[Callable[[], Any]] = None,
    ) -> bool:
        norm_agent = cls.require_valid_agent_id(agent_id)
        deleted = await _memory_store().delete_agent_memory(
            memory_id=memory_id,
            agent_id=norm_agent,
            tx_opener=session_factory,
        )
        if deleted:
            await cls._refresh_agent_cache(norm_agent, session_factory=session_factory)
        return deleted

    @classmethod
    async def migrate_legacy_chat_memories_to_monika(
        cls,
        *,
        user_ids: tuple[str, ...] = ("__agent__", "default"),
        session_factory: Optional[Callable[[], Any]] = None,
    ) -> int:
        """Idempotently migrate legacy chat_memory_user / chat_memory_agent rows into agent_memories('monika')."""
        chat_store = resolve_port("agent_chat_store", AgentChatStorePort)
        migrated = 0
        async with chat_store.open_tx() as tx:
            for uid in user_ids:
                rows = await chat_store.list_active_user_preferences(
                    tx=tx,
                    user_id=uid,
                    categories=("chat_memory_user", "chat_memory_agent"),
                )
                for row in rows:
                    val = str(getattr(row, "value_json", "") or "").strip()
                    key = str(getattr(row, "key", "") or "").strip()
                    cat = str(getattr(row, "category", "general") or "general")
                    if not val or not key:
                        continue
                    try:
                        await cls.upsert_memory(
                            agent_id=MONIKA_AGENT_ID,
                            category=cat,
                            key=key,
                            value=val,
                            source="migration",
                            session_factory=session_factory,
                        )
                        migrated += 1
                    except AgentMemoryValidationError:
                        logger.debug("Skipped unsafe/invalid legacy chat memory key=%s", key)
        return migrated

    @classmethod
    async def get_core_memory_layers(
        cls,
        *,
        chronicle_limit: int = 30,
        session_factory: Optional[Callable[[], Any]] = None,
    ) -> Dict[str, Any]:
        """Return Layer 0 TRADING_SOUL.md (read-only), Layer 1 MACRO_REALITY.md, and MarketChronicle entries."""
        soul_path = resolve_config_path("TRADING_SOUL.md")
        macro_path = resolve_config_path("MACRO_REALITY.md")

        soul_text = soul_path.read_text(encoding="utf-8", errors="replace") if soul_path.exists() else ""
        macro_text = macro_path.read_text(encoding="utf-8", errors="replace") if macro_path.exists() else ""
        chronicles = await _memory_store().list_market_chronicles(
            limit=chronicle_limit,
            tx_opener=session_factory,
        )
        return {
            "trading_soul": {
                "filename": "TRADING_SOUL.md",
                "read_only": True,
                "exists": soul_path.exists(),
                "content": soul_text,
            },
            "macro_reality": {
                "filename": "MACRO_REALITY.md",
                "read_only": False,
                "exists": macro_path.exists(),
                "content": macro_text,
            },
            "market_chronicle": [dict(c) for c in chronicles],
        }


__all__ = [
    "AgentMemoryService",
    "AgentMemoryValidationError",
    "FORBIDDEN_MEMORY_KEYS",
    "MAX_AGENT_MEMORY_CHARS",
]
