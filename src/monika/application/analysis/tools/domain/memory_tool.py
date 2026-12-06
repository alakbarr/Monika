# ==============================================================================
# File: analysis/tools/domain/memory_tool.py
# ==============================================================================

"""
Isolated Curated Persistent Memory Tool (`memory`).

Provides safe, bounded cross-session memory notes strictly isolated to
`chat_memory_user` (per-user) and `chat_memory_agent` (admin-only global agent notes).
Never writes to risk/system preference categories (`event_blacklist`, `risk_cap`,
`trading_hours`, `chart_workspace`) and never imports infrastructure modules directly.
"""

from __future__ import annotations

import logging
import re
from typing import Any, Dict, Literal, Optional

from pydantic import BaseModel, Field

from monika.application.analysis.tools.registry import ToolHandler, register_tool
from monika.application.analysis.tools.unified_registry import ToolCapability, unified_tool_registry
from monika.core.security.prompt_injection_scanner import PromptInjectionScanner
from monika.domain.ports.agent_chat_store_port import AgentChatStorePort

logger = logging.getLogger("TradingAgent.Tools.Memory")

MAX_MEMORY_CHARS_PER_SCOPE = 2500
_FORBIDDEN_CATEGORIES_AND_KEYS = frozenset(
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
_SCOPE_TO_CATEGORY: Dict[str, str] = {
    "user": "chat_memory_user",
    "agent": "chat_memory_agent",
}


def _get_store() -> AgentChatStorePort:
    from monika.application.bootstrap import resolve_port

    return resolve_port("agent_chat_store", AgentChatStorePort)


def _normalize_key(raw_key: Optional[str]) -> str:
    cleaned = re.sub(r"[^a-zA-Z0-9_\-.]", "_", str(raw_key or "").strip().lower()).strip("_")
    return cleaned[:64]


def _resolve_caller_context(context: Optional[Any], executor: Optional[Any]) -> tuple[str, bool, bool, Optional[Any]]:
    """Extract (principal_or_user_id, is_admin, untrusted_ingested, db_session) from executor or dict context."""
    principal_id = ""
    user_id = ""
    is_admin = False
    untrusted_ingested = False
    db_session: Optional[Any] = None

    for src in (executor, context):
        if src is None:
            continue
        if isinstance(src, dict):
            if not principal_id and src.get("principal_id"):
                principal_id = str(src["principal_id"]).strip()
            if not user_id and src.get("user_id"):
                user_id = str(src["user_id"]).strip()
            if src.get("is_admin"):
                is_admin = True
            if src.get("untrusted_content_ingested"):
                untrusted_ingested = True
            if db_session is None and src.get("session") is not None:
                db_session = src["session"]
        else:
            pid_attr = getattr(src, "principal_id", None)
            if not principal_id and pid_attr:
                principal_id = str(pid_attr).strip()
            uid_attr = getattr(src, "user_id", None)
            if not user_id and uid_attr:
                user_id = str(uid_attr).strip()
            if getattr(src, "is_admin", False):
                is_admin = True
            if getattr(src, "untrusted_content_ingested", False):
                untrusted_ingested = True
            if db_session is None and getattr(src, "session", None) is not None:
                db_session = getattr(src, "session", None)

    return principal_id or user_id, is_admin, untrusted_ingested, db_session


class MemoryActionInput(BaseModel):
    """Save, update, list, or delete persistent cross-session user preferences, notes, reminders, and agent memories."""

    action: Literal["add", "replace", "remove", "list"] = Field(
        ..., description="Operation: 'add' (create/append), 'replace' (overwrite/patch), 'remove', or 'list'."
    )
    scope: Literal["user", "agent"] = Field(
        "user", description="Memory namespace: 'user' (caller's preferences/notes) or 'agent' (admin-only global note)."
    )
    key: Optional[str] = Field(None, description="Short unique memory key (e.g. 'preferred_pairs', 'response_style').")
    value: Optional[str] = Field(None, description="Concise factual memory note text to store.")
    old_text: Optional[str] = Field(
        None, description="Optional substring to replace inside existing entry when action='replace'."
    )
    target_agent: Optional[str] = Field(
        None,
        description="Optional isolated agent_id ('monika' or canonical task_role) for per-agent memory store.",
    )
    category: Optional[str] = Field(
        None,
        description="Optional category label when targeting per-agent memory store (default 'general').",
    )


async def _run_memory_op(
    params: MemoryActionInput,
    *,
    store: AgentChatStorePort,
    tx: object,
    target_uid: str,
    category: str,
) -> Dict[str, Any]:
    existing = await store.list_active_user_preferences(tx=tx, user_id=target_uid, categories=(category,))
    scoped_rows = [r for r in existing if r.category == category and r.user_id == target_uid]

    if params.action == "list":
        entries = [{"key": r.key, "value": r.value_json} for r in scoped_rows]
        used_chars = sum(len(r.key) + len(r.value_json) for r in scoped_rows)
        return {
            "status": "success",
            "scope": params.scope,
            "category": category,
            "count": len(entries),
            "used_chars": used_chars,
            "max_chars": MAX_MEMORY_CHARS_PER_SCOPE,
            "entries": entries,
        }

    key = _normalize_key(params.key)
    if not key:
        return {"status": "error", "error": "Parameter 'key' wajib diisi untuk operasi memory."}
    if key in _FORBIDDEN_CATEGORIES_AND_KEYS:
        return {
            "status": "error",
            "error": f"Key '{key}' dilarang di memory tool (termasuk kategori sistem/risiko terproteksi).",
        }

    if params.action == "remove":
        removed = await store.delete_user_preference(tx=tx, user_id=target_uid, category=category, key=key)
        if not removed:
            return {"status": "error", "error": f"Memory entry '{key}' tidak ditemukan pada scope '{params.scope}'."}
        return {"status": "success", "action": "remove", "scope": params.scope, "key": key}

    raw_value = str(params.value or "").strip()
    if not raw_value:
        return {"status": "error", "error": "Parameter 'value' tidak boleh kosong."}

    scan_res = PromptInjectionScanner.scan(raw_value)
    if not scan_res.is_safe:
        return {
            "status": "error",
            "error": f"Memory ditolak oleh PromptInjectionScanner (score={scan_res.threat_score:.2f}).",
        }

    existing_map = {r.key: r.value_json for r in scoped_rows}
    if params.action == "replace" and params.old_text and key in existing_map:
        new_value = existing_map[key].replace(params.old_text, raw_value)
    elif params.action == "add" and key in existing_map and raw_value not in existing_map[key]:
        new_value = f"{existing_map[key]}; {raw_value}"
    else:
        new_value = raw_value

    other_chars = sum(len(k) + len(v) for k, v in existing_map.items() if k != key)
    projected_total = other_chars + len(key) + len(new_value)
    if projected_total > MAX_MEMORY_CHARS_PER_SCOPE:
        return {
            "status": "error",
            "error": (
                f"Batas kapasitas memory ({MAX_MEMORY_CHARS_PER_SCOPE} karakter) terlampaui "
                f"({projected_total} karakter). Hapus atau ringkas entri lama terlebih dahulu."
            ),
        }

    await store.upsert_user_preference(
        tx=tx,
        user_id=target_uid,
        category=category,
        key=key,
        value_json=new_value,
    )
    return {
        "status": "success",
        "action": params.action,
        "scope": params.scope,
        "category": category,
        "key": key,
        "value": new_value,
        "used_chars": projected_total,
        "max_chars": MAX_MEMORY_CHARS_PER_SCOPE,
    }


async def _run_target_agent_memory_op(
    params: MemoryActionInput,
    *,
    is_admin: bool,
    untrusted_ingested: bool,
) -> Dict[str, Any]:
    from monika.application.services.agent_memory_service import (
        AgentMemoryService,
        AgentMemoryValidationError,
    )
    from monika.domain.agents.hierarchy import MONIKA_AGENT_ID, normalize_agent_id

    norm_agent = normalize_agent_id(str(params.target_agent or ""))
    if norm_agent is None:
        return {"status": "error", "error": f"Agent target '{params.target_agent}' tidak dikenal."}

    if params.action != "list":
        if untrusted_ingested:
            return {
                "status": "error",
                "error": (
                    "Penulisan memory diblokir otomatis pada turn yang memproses konten eksternal/dokumen "
                    "tidak terpercaya untuk mencegah memory poisoning. Minta konfirmasi eksplisit user."
                ),
            }
        if norm_agent != MONIKA_AGENT_ID and not is_admin:
            return {
                "status": "error",
                "error": f"Akses Ditolak: Modifikasi memory agent '{norm_agent}' hanya diizinkan untuk Admin.",
            }

    if params.action == "list":
        rows = await AgentMemoryService.list_memories(agent_id=norm_agent, category=params.category)
        return {
            "status": "success",
            "target_agent": norm_agent,
            "count": len(rows),
            "entries": rows,
        }

    key = _normalize_key(params.key)
    if not key:
        return {"status": "error", "error": "Parameter 'key' wajib diisi untuk operasi memory."}
    if key in _FORBIDDEN_CATEGORIES_AND_KEYS:
        return {
            "status": "error",
            "error": f"Key '{key}' dilarang di memory tool (termasuk kategori sistem/risiko terproteksi).",
        }

    if params.action == "remove":
        rows = await AgentMemoryService.list_memories(agent_id=norm_agent, include_inactive=True)
        match = next((r for r in rows if str(r.get("key")) == key), None)
        if match is None:
            return {"status": "error", "error": f"Memory entry '{key}' tidak ditemukan pada agent '{norm_agent}'."}
        await AgentMemoryService.delete_memory(agent_id=norm_agent, memory_id=int(str(match["id"])))
        return {"status": "success", "action": "remove", "target_agent": norm_agent, "key": key}

    raw_value = str(params.value or "").strip()
    if not raw_value:
        return {"status": "error", "error": "Parameter 'value' tidak boleh kosong."}

    rows = await AgentMemoryService.list_memories(agent_id=norm_agent)
    existing = next((r for r in rows if str(r.get("key")) == key), None)
    new_value = raw_value
    if existing is not None:
        prev_val = str(existing.get("value") or "")
        if params.action == "replace" and params.old_text:
            new_value = prev_val.replace(params.old_text, raw_value)
        elif params.action == "add" and raw_value not in prev_val:
            new_value = f"{prev_val}; {raw_value}"

    try:
        saved = await AgentMemoryService.upsert_memory(
            agent_id=norm_agent,
            category=params.category or "general",
            key=key,
            value=new_value,
            source="monika",
        )
    except AgentMemoryValidationError as exc:
        return {"status": "error", "error": str(exc)}
    return {
        "status": "success",
        "action": params.action,
        "target_agent": norm_agent,
        "entry": saved,
    }


@unified_tool_registry.register(
    name="memory",
    category="MEMORY",
    input_model=MemoryActionInput,
    capability=ToolCapability.WORKSPACE_WRITE,
    parallel_safe=False,
)
async def handle_memory_tool(
    params: MemoryActionInput,
    context: Optional[Any] = None,
    session: Optional[Any] = None,
    executor: Optional[Any] = None,
) -> Dict[str, Any]:
    """Manage curated, isolated per-user, admin-agent, or per-agent persistent memory notes."""
    caller_uid, is_admin, untrusted_ingested, ctx_session = _resolve_caller_context(context, executor)
    if params.target_agent:
        return await _run_target_agent_memory_op(
            params,
            is_admin=is_admin,
            untrusted_ingested=untrusted_ingested,
        )
    category = _SCOPE_TO_CATEGORY[params.scope]

    if params.scope == "agent":
        if params.action != "list" and not is_admin:
            return {
                "status": "error",
                "error": "Akses Ditolak: Modifikasi memory scope 'agent' hanya diizinkan untuk Admin.",
            }
        target_uid = "__agent__"
    else:
        if not caller_uid:
            return {
                "status": "error",
                "error": "Fail-closed: user_id pemanggil tidak tersedia untuk operasi memory scope 'user'.",
            }
        target_uid = caller_uid

    if params.action != "list" and untrusted_ingested:
        return {
            "status": "error",
            "error": (
                "Penulisan memory diblokir otomatis pada turn yang memproses konten eksternal/dokumen "
                "tidak terpercaya untuk mencegah memory poisoning. Minta konfirmasi eksplisit user."
            ),
        }

    store = _get_store()
    eff_session = session or ctx_session
    if eff_session is not None:
        return await _run_memory_op(params, store=store, tx=eff_session, target_uid=target_uid, category=category)

    async with store.open_tx() as tx:
        return await _run_memory_op(params, store=store, tx=tx, target_uid=target_uid, category=category)


@register_tool("memory", aliases=["user_memory", "curated_memory"], category="MEMORY", parallel_safe=False)
class MemoryToolHandler(ToolHandler):
    name = "memory"
    category = "MEMORY"
    parallel_safe = False

    async def execute(self, args: Dict[str, Any], session: Any, executor: Optional[Any] = None, **kwargs) -> Any:
        input_obj = MemoryActionInput(**args) if isinstance(args, dict) else args
        return await handle_memory_tool(input_obj, context=executor, session=session, executor=executor)
