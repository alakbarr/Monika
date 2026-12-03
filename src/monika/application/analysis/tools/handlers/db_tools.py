# ==============================================================================
# File: analysis/tools/handlers/db_tools.py
# ==============================================================================

"""
Database inspection and query tool handlers for authorized Admin operator.
Provides schema discovery and bounded, read-only SELECT operations with
data masking and SQL injection immunity via ToolTradeIntelStorePort.
"""

import re
from typing import Any, Dict, List, Optional

from monika.application.analysis.tools.base_handler import ToolHandler
from monika.application.analysis.tools.registry import register_tool
from monika.domain.ports.tool_trade_intel_store_port import ToolTradeIntelStorePort


def _store() -> ToolTradeIntelStorePort:
    from monika.application.bootstrap import resolve_port

    return resolve_port("tool_trade_intel_store", ToolTradeIntelStorePort)


def get_table_model_map() -> Dict[str, type]:
    """Return a mapping of table name -> ORM declarative model class."""
    return _store().get_table_model_map()


def _serialize_row(row: Any, columns: Optional[List[str]] = None) -> Dict[str, Any]:
    """Serialize an ORM row to a JSON-safe dictionary with sensitive values masked."""
    return dict(_store().serialize_table_row(row=row, columns=columns))


TABLE_ALIASES = {
    "trade_signals": "mt5_signals",
    "signals": "mt5_signals",
    "paper_trades": "paper_trade_records",
    "paper_trade": "paper_trade_records",
    "paper_records": "paper_trade_records",
    "trades": "paper_trade_records",
    "position": "positions",
    "system_configs": "system_config",
    "risk_state": "system_config",
    "config": "system_config",
    "asset_analyses": "asset_analysis",
    "analyses": "asset_analysis",
    "reflections": "decision_reflections",
    "decision_reflection": "decision_reflections",
    "journal": "trader_journal_notes",
    "journal_notes": "trader_journal_notes",
}

FORBIDDEN_SQL_PATTERNS = [
    r"\b(INSERT|UPDATE|DELETE|DROP|ALTER|TRUNCATE|CREATE|GRANT|REVOKE|EXEC|EXECUTE)\b",
    r"\b(VACUUM|REINDEX|LOCK|SET|RESET)\b",
    r";\s*\S+",  # Multi-statement prevention
    r"--",  # SQL line comments (potential injection obfuscation)
    r"/\*.*?\*/",  # SQL block comments
]


async def handle_inspect_database_schema(
    args: Dict[str, Any], session: Optional[Any] = None, executor: Optional[Any] = None, **kwargs
) -> Dict[str, Any]:
    """Inspect database tables and column definitions. Admin only."""
    if executor is not None and not getattr(executor, "is_admin", False):
        return {
            "status": "error",
            "error": "Akses Ditolak: Inspeksi database hanya diizinkan untuk Admin.",
            "is_admin": False,
        }

    raw_filter = args.get("table_name", "").strip().lower() if args.get("table_name") else None
    table_filter = TABLE_ALIASES.get(raw_filter, raw_filter) if raw_filter else None
    return dict(_store().inspect_database_schema(table_filter=table_filter))


async def handle_read_database_records(
    args: Dict[str, Any], session: Optional[Any] = None, executor: Optional[Any] = None, **kwargs
) -> Dict[str, Any]:
    """Query records from a specific table with filters and pagination. Admin only."""
    if executor is not None and not getattr(executor, "is_admin", False):
        return {
            "status": "error",
            "error": "Akses Ditolak: Pembacaan data database hanya diizinkan untuk Admin.",
            "is_admin": False,
        }

    effective_session = session or getattr(executor, "session", None)
    if not effective_session:
        return {"status": "error", "error": "Database session not available."}

    raw_table_name = str(args.get("table_name", "")).strip().lower()
    table_name = TABLE_ALIASES.get(raw_table_name, raw_table_name)
    filters = args.get("filters") if isinstance(args.get("filters"), dict) else None
    order_by = args.get("order_by") if isinstance(args.get("order_by"), str) else None
    limit = min(max(int(args.get("limit") or 10), 1), 50)
    offset = max(int(args.get("offset") or 0), 0)
    selected_cols = args.get("columns") if isinstance(args.get("columns"), list) else None

    res = dict(
        await _store().read_table_records(
            tx=effective_session,
            table_name=table_name,
            filters=filters,
            order_by=order_by,
            limit=limit,
            offset=offset,
            columns=selected_cols,
        )
    )
    rows = res.get("rows") or res.get("records") or []
    res.setdefault("limit_applied", limit)
    res.setdefault("truncated", isinstance(rows, list) and len(rows) >= limit)
    return res


async def handle_query_database_sql(
    args: Dict[str, Any], session: Optional[Any] = None, executor: Optional[Any] = None, **kwargs
) -> Dict[str, Any]:
    """Execute a read-only SELECT SQL query with strict bounds and SQL injection/DDL protection. Admin only."""
    if not getattr(executor, "is_admin", False):
        return {
            "status": "error",
            "error": "Akses Ditolak: Query database SQL hanya diizinkan untuk Admin.",
            "is_admin": False,
        }

    sql = str(args.get("sql") or args.get("query") or "").strip()
    if not sql:
        return {"status": "error", "error": "Parameter 'sql' query tidak boleh kosong."}

    # Remove trailing semicolon
    sql = sql.rstrip(";").strip()

    # 1. Enforce SELECT / CTE only
    if not re.match(r"^(SELECT|WITH)\b", sql, re.IGNORECASE):
        return {
            "status": "error",
            "error": "Hanya query SELECT atau CTE (WITH) yang diizinkan demi keamanan database.",
        }

    # 2. Check forbidden modification keywords
    for pat in FORBIDDEN_SQL_PATTERNS:
        if re.search(pat, sql, re.IGNORECASE):
            return {
                "status": "error",
                "error": f"Query ditolak karena mengandung pola terlarang atau berbahaya: '{pat}'.",
            }

    effective_session = session or getattr(executor, "session", None)
    if not effective_session:
        return {"status": "error", "error": "Database session not available."}

    # 3. Enforce / inject LIMIT 50
    has_limit = re.search(r"\bLIMIT\s+(\d+)", sql, re.IGNORECASE)
    limit_clamped = False
    if has_limit:
        lim = int(has_limit.group(1))
        if lim > 50:
            sql = re.sub(r"\bLIMIT\s+\d+", "LIMIT 50", sql, flags=re.IGNORECASE)
            limit_clamped = True
    else:
        sql = f"{sql} LIMIT 50"

    res = dict(await _store().execute_readonly_sql(tx=effective_session, sql=sql))
    rows = res.get("rows") or []
    res.setdefault("limit_applied", 50)
    res.setdefault("truncated", bool(limit_clamped or (isinstance(rows, list) and len(rows) >= 50)))
    return res


# =============================================================================
# Tool Registry Bindings
# =============================================================================


@register_tool(
    "inspect_database_schema", aliases=["db_schema", "inspect_schema"], category="DATABASE", parallel_safe=True
)
class InspectDatabaseSchemaHandler(ToolHandler):
    name = "inspect_database_schema"
    category = "DATABASE"
    parallel_safe = True

    async def execute(self, args: Dict[str, Any], session: Any, executor: Optional[Any] = None, **kwargs) -> Any:
        return await handle_inspect_database_schema(args, session=session, executor=executor, **kwargs)


@register_tool("read_database_records", aliases=["query_database", "read_db"], category="DATABASE", parallel_safe=True)
class ReadDatabaseRecordsHandler(ToolHandler):
    name = "read_database_records"
    category = "DATABASE"
    parallel_safe = True

    async def execute(self, args: Dict[str, Any], session: Any, executor: Optional[Any] = None, **kwargs) -> Any:
        return await handle_read_database_records(args, session=session, executor=executor, **kwargs)


@register_tool("query_database_sql", aliases=["sql_query", "raw_query_sql"], category="DATABASE", parallel_safe=True)
class QueryDatabaseSqlHandler(ToolHandler):
    name = "query_database_sql"
    category = "DATABASE"
    parallel_safe = True

    async def execute(self, args: Dict[str, Any], session: Any, executor: Optional[Any] = None, **kwargs) -> Any:
        return await handle_query_database_sql(args, session=session, executor=executor, **kwargs)


async def handle_backup_database(
    args: Dict[str, Any], session: Optional[Any] = None, executor: Optional[Any] = None, **kwargs
) -> Dict[str, Any]:
    """Trigger an on-demand PostgreSQL database backup via pg_dump. Admin only."""
    if not getattr(executor, "is_admin", False):
        return {
            "status": "error",
            "error": "Akses Ditolak: Backup database hanya diizinkan untuk Admin.",
            "is_admin": False,
        }
    try:
        from monika.core.config.settings import load_settings

        settings = load_settings()
        force = bool(args.get("force", True))
        res: Dict[str, Any] = dict(await _store().create_database_backup(settings=settings, force=force))
        if res.get("status") in ("unavailable", "skipped") or res.get("skipped"):
            return {"status": "unavailable", **res}
        return {"status": "success" if res.get("success") else "error", **res}
    except Exception as e:
        return {"status": "error", "error": f"Database backup execution error: {str(e)}"}


@register_tool(
    "backup_database", aliases=["create_db_backup", "dump_database"], category="DATABASE", parallel_safe=False
)
class BackupDatabaseHandler(ToolHandler):
    name = "backup_database"
    category = "DATABASE"
    parallel_safe = False

    async def execute(self, args: Dict[str, Any], session: Any, executor: Optional[Any] = None, **kwargs) -> Any:
        return await handle_backup_database(args, session=session, executor=executor, **kwargs)
