# ==============================================================================
# File: analysis/tools/handlers/execution_handlers.py
# ==============================================================================

"""
MT5 Execution, Headless Compilation, Log Inspection, and Deal/Order History Handlers.
Provides tools for headless MQL5 EA compilation, multi-directory MT5/EA log search,
MT5 Algo Trading button inspection, and read-only broker deal/order history queries.
"""

from __future__ import annotations

import asyncio
from datetime import datetime, timedelta, timezone
from decimal import Decimal
import json
import logging
import os
from pathlib import Path
from typing import Any, Dict, List, Optional

from monika.application.analysis.tools.base_handler import ToolHandler
from monika.application.analysis.tools.kernel.output_spiller import truncate_and_spill_output
from monika.application.analysis.tools.registry import register_tool
from monika.application.bootstrap import resolve_port
from monika.core.platform import safe_subprocess_run
from monika.core.security.log_redactor import redact_sensitive_text
from monika.domain.ports.broker_gateway_port import BrokerGatewayPort
from monika.domain.ports.onboarding_infra_port import BrokerEaInstallerPort
from monika.domain.ports.tool_runtime_port import ToolRuntimePort
from monika.domain.ports.tool_trade_intel_runtime_port import ToolTradeIntelRuntimePort

logger = logging.getLogger("TradingAgent.Tools.ExecutionHandlers")


def _detect_log_encoding(path: Path) -> str:
    """Inspect file header bytes to distinguish UTF-16LE/BE BOM or nulls from UTF-8 without mojibake."""
    with path.open("rb") as fh:
        head = fh.read(512)
    if head.startswith(b"\xff\xfe"):
        return "utf-16-le"
    if head.startswith(b"\xfe\xff"):
        return "utf-16-be"
    if head.startswith(b"\xef\xbb\xbf"):
        return "utf-8-sig"
    if b"\x00" in head:
        return "utf-16-le"
    return "utf-8"


def _read_decoded_text_file(path: Path) -> str:
    """Decode UTF-16LE/BE or UTF-8 log files via Path.read_text with UTF-8 fallback."""
    encoding = _detect_log_encoding(path)
    try:
        return path.read_text(encoding=encoding, errors="replace").lstrip("\ufeff")
    except OSError, UnicodeError:
        if encoding == "utf-8":
            raise
        return path.read_text(encoding="utf-8", errors="replace").lstrip("\ufeff")


def _resolve_mt5_broker_client(settings: Optional[Dict[str, Any]] = None) -> Any:
    """Resolve active MT5/broker client safely across both trade-intel and runtime ports."""
    try:
        client = resolve_port("tool_trade_intel_runtime_port", ToolTradeIntelRuntimePort).get_broker_client(settings)
        if client is not None:
            return client
    except Exception as err:
        logger.debug(f"Primary trade-intel broker client resolution skipped: {err}")
    try:
        return resolve_port("tool_runtime_port", ToolRuntimePort).get_broker_client()
    except Exception:
        return None


def _parse_iso_utc(raw: Any) -> Optional[datetime]:
    if not raw:
        return None
    if isinstance(raw, datetime):
        return raw.astimezone(timezone.utc) if raw.tzinfo is not None else raw.replace(tzinfo=timezone.utc)
    if isinstance(raw, str):
        text = raw.strip()
        if not text:
            return None
        try:
            dt = datetime.fromisoformat(text.replace("Z", "+00:00"))
            return dt.astimezone(timezone.utc) if dt.tzinfo is not None else dt.replace(tzinfo=timezone.utc)
        except ValueError:
            return None
    return None


def _collect_mt5_data_roots(settings: Dict[str, Any]) -> List[Path]:
    """Collect deduplicated MT5 terminal/data directories including portable data_path."""
    from monika.core.config.settings import resolve_mt5_config

    roots: List[Path] = []
    mt5_cfg = resolve_mt5_config(settings)
    mt5_path = os.getenv("MT5_PATH") or mt5_cfg.get("path")
    cfg_data_path = mt5_cfg.get("data_path")
    if isinstance(cfg_data_path, str) and cfg_data_path.strip():
        roots.append(Path(cfg_data_path.strip()))

    if mt5_cfg or mt5_path:
        try:
            term_info: Any = resolve_port("tool_runtime_port", ToolRuntimePort).get_terminal_info()
            data_path = getattr(term_info, "data_path", None) if term_info is not None else None
            term_path = getattr(term_info, "path", None) if term_info is not None else None
            path_matches = True
            if mt5_path and isinstance(term_path, str) and term_path.strip():
                mt5_target = Path(str(mt5_path)).resolve()
                path_matches = Path(term_path.strip()).resolve() in (mt5_target, mt5_target.parent)
            if path_matches and isinstance(data_path, str) and data_path.strip():
                roots.append(Path(data_path.strip()))
        except Exception as err:
            logger.debug(f"Terminal data_path inspection skipped: {err}")

    appdata = os.getenv("APPDATA")
    if appdata:
        terminal_base = Path(appdata) / "MetaQuotes" / "Terminal"
        if terminal_base.exists():
            for inst_dir in sorted(terminal_base.glob("*")):
                if inst_dir.is_dir():
                    roots.append(inst_dir)

    if mt5_path:
        roots.append(Path(str(mt5_path)).parent)

    deduped: List[Path] = []
    seen: set[str] = set()
    for r in roots:
        key = str(r).lower()
        if key not in seen:
            seen.add(key)
            deduped.append(r)
    return deduped


async def handle_compile_mql5_ea(
    args: Dict[str, Any], session: Optional[Any] = None, executor: Optional[Any] = None, **kwargs
) -> Dict[str, Any]:
    """Compile MQL5 source file (.mq5) into executable binary (.ex5) using metaeditor64.exe."""
    _ = (session, executor, kwargs)
    if bool(args.get("deploy", False)):
        from monika.core.config.settings import load_settings, resolve_mt5_config

        settings = load_settings()
        exec_cfg = settings.get("execution", {}) if isinstance(settings.get("execution"), dict) else {}
        common_raw = str(exec_cfg.get("mt5_common_dir", "") or "").strip()
        mt5_path = os.getenv("MT5_PATH") or resolve_mt5_config(settings).get("path")
        ea_port = resolve_port("broker_ea_installer_port", BrokerEaInstallerPort)
        resolved_src = (
            await asyncio.to_thread(lambda p=str(args["source_path"]): Path(p).resolve())
            if args.get("source_path")
            else None
        )
        sync_res = await asyncio.to_thread(
            ea_port.sync_and_deploy_ea,
            source_path=resolved_src,
            compile_if_needed=True,
            force_compile=bool(args.get("force", True)),
            auto_restart=bool(args.get("auto_restart", False)),
            terminal_path=mt5_path,
            common_files_dir=Path(common_raw) if common_raw else None,
        )
        comp = sync_res.compile_result
        compiled_ok = bool(comp and (comp.compiled or comp.skipped_up_to_date))
        return {
            "status": "success" if compiled_ok else "failed",
            "compiled": bool(comp and comp.compiled),
            "source_file": comp.source_path if comp else "",
            "output_binary": comp.output_binary if comp else None,
            "any_updated": sync_res.any_updated,
            "any_restarted": sync_res.any_restarted,
            "log": comp.log if comp else sync_res.message,
        }

    source_path_raw = args.get("source_path")

    def _resolve_compile_source_sync(raw_src: Any) -> tuple[Optional[Path], Optional[str]]:
        if raw_src and Path(raw_src).exists():
            p = Path(raw_src).resolve()
            return p, (None if p.exists() else f"Source file not found: {p}")
        from monika.core.paths import PACKAGE_ROOT, get_repo_root, is_packaged_runtime

        base_pkg = PACKAGE_ROOT if is_packaged_runtime() else (get_repo_root() / "src" / "monika")
        default_ea = base_pkg / "infrastructure" / "brokers" / "ea_bridge" / "AIAgent_EA.mq5"
        if default_ea.exists():
            p = default_ea.resolve()
            return p, None
        if not raw_src:
            return None, "Missing required parameter 'source_path'"
        p = Path(raw_src).resolve()
        return p, (None if p.exists() else f"Source file not found: {p}")

    source_path, err_msg = await asyncio.to_thread(_resolve_compile_source_sync, source_path_raw)
    if err_msg is not None or source_path is None:
        return {"status": "error", "error": err_msg or "Missing required parameter 'source_path'"}
    if source_path.suffix.lower() != ".mq5":
        return {"status": "error", "error": f"File must be an MQL5 source file (.mq5): {source_path.name}"}

    from monika.core.config.settings import load_settings, resolve_mt5_config

    settings = load_settings()
    mt5_path = os.getenv("MT5_PATH") or resolve_mt5_config(settings).get("path")
    editor_candidates = []
    if mt5_path:
        mt5_dir = Path(mt5_path).parent
        editor_candidates.extend(
            [
                mt5_dir / "metaeditor64.exe",
                mt5_dir / "metaeditor.exe",
            ]
        )
    editor_candidates.extend(
        [
            Path("C:/Program Files/MetaTrader 5/metaeditor64.exe"),
            Path("C:/Program Files/MetaTrader 5/metaeditor.exe"),
            Path("C:/Program Files (x86)/MetaTrader 5/metaeditor.exe"),
        ]
    )

    editor_path = None
    for cand in editor_candidates:
        if cand.exists():
            editor_path = cand
            break

    if not editor_path:
        return {
            "status": "unavailable",
            "message": "metaeditor64.exe not found. MetaTrader 5 compiler is not installed or MT5_PATH is not configured.",
            "source_path": str(source_path),
        }

    log_path = source_path.parent / f"{source_path.stem}_compile.log"
    cmd = [
        str(editor_path),
        f"/compile:{source_path}",
        f"/log:{log_path}",
    ]

    try:
        retcode, stdout, stderr = await safe_subprocess_run(cmd, timeout=60)
        ex5_path = source_path.with_suffix(".ex5")

        log_content = ""
        if log_path.exists():
            log_content = await asyncio.to_thread(_read_decoded_text_file, log_path)

        compiled_successfully = ex5_path.exists() and ex5_path.stat().st_size > 0
        return {
            "status": "success" if compiled_successfully else "failed",
            "compiled": compiled_successfully,
            "source_file": str(source_path),
            "output_binary": str(ex5_path) if compiled_successfully else None,
            "binary_size_bytes": ex5_path.stat().st_size if compiled_successfully else 0,
            "editor_used": str(editor_path),
            "log": log_content.strip() or stdout.strip(),
        }
    except Exception as e:
        return {"status": "error", "error": f"Compilation failed: {str(e)}"}


async def handle_get_mt5_broker_logs(
    args: Dict[str, Any], session: Optional[Any] = None, executor: Optional[Any] = None, **kwargs
) -> Dict[str, Any]:
    """Read and search daily logs from both MT5 Terminal Logs/ and MQL5/Logs/ directories."""
    _ = (session, executor, kwargs)
    try:
        raw_lines = int(args.get("lines", 100))
    except TypeError, ValueError:
        raw_lines = 100
    lines_to_read = max(1, min(raw_lines, 1000))

    raw_date = str(args.get("date") or "").strip()
    date_candidates = (
        [raw_date]
        if raw_date
        else list(
            dict.fromkeys(
                [
                    datetime.now(timezone.utc).astimezone().strftime("%Y%m%d"),
                    datetime.now(timezone.utc).strftime("%Y%m%d"),
                ]
            )
        )
    )
    source_scope = str(args.get("source") or "all").strip().lower()
    if source_scope not in ("all", "terminal", "ea"):
        source_scope = "all"

    filter_terms: List[str] = []
    for key in ("pattern", "symbol", "ticket"):
        val = args.get(key)
        if val is not None and str(val).strip():
            filter_terms.append(str(val).strip().lower())

    from monika.core.config.settings import load_settings

    settings = load_settings() or {}
    roots = _collect_mt5_data_roots(settings)

    log_files: List[tuple[str, str, Path]] = []
    for date_str in date_candidates:
        found_kinds: set[str] = set()
        for root in roots:
            checks: List[tuple[str, Path]] = []
            if source_scope in ("all", "terminal") and "terminal" not in found_kinds:
                checks.append(("terminal", root / "Logs" / f"{date_str}.log"))
            if source_scope in ("all", "ea") and "ea" not in found_kinds:
                checks.append(("ea", root / "MQL5" / "Logs" / f"{date_str}.log"))
            for src_kind, candidate in checks:
                if candidate.exists():
                    found_kinds.add(src_kind)
                    log_files.append((src_kind, date_str, candidate))
        if log_files and not raw_date:
            break

    if not log_files:
        return {
            "status": "not_found",
            "date": date_candidates[0],
            "source": source_scope,
            "message": f"No MT5 broker/EA log file found for date {date_candidates[0]}.",
            "logs": [],
        }

    all_matched: List[str] = []
    total_scanned = 0
    files_read: List[str] = []
    try:
        for src_kind, _d_str, log_path in log_files:
            content = await asyncio.to_thread(_read_decoded_text_file, log_path)
            files_read.append(f"{src_kind}:{log_path}")
            for raw_line in content.splitlines():
                line = raw_line.strip()
                if not line:
                    continue
                total_scanned += 1
                if filter_terms:
                    line_low = line.lower()
                    if not all(term in line_low for term in filter_terms):
                        continue
                redacted = redact_sensitive_text(line)
                prefix = f"[{src_kind}] " if len(log_files) > 1 else ""
                all_matched.append(f"{prefix}{redacted}")

        recent_lines = all_matched[-lines_to_read:] if len(all_matched) > lines_to_read else all_matched
        joined_full = "\n".join(all_matched)
        spilled_notice = None
        if len(joined_full) > 9000 or len(all_matched) > lines_to_read:
            _spilled_preview, was_spilled = truncate_and_spill_output(
                joined_full, tool_name="get_mt5_broker_logs", max_chars=9000
            )
            if was_spilled and "--- [OUTPUT TRUNCATED:" in _spilled_preview:
                spilled_notice = _spilled_preview.split("--- [OUTPUT TRUNCATED:", 1)[1].split("] ---", 1)[0].strip()

        return {
            "status": "success",
            "date": log_files[0][1],
            "source": source_scope,
            "file": str(log_files[0][2]),
            "files_read": files_read,
            "total_lines": total_scanned,
            "matched_lines": len(all_matched),
            "returned_lines": len(recent_lines),
            "truncated": len(all_matched) > len(recent_lines),
            "spill_info": spilled_notice,
            "logs": recent_lines,
        }
    except Exception as e:
        return {"status": "error", "error": f"Failed to read MT5 log: {str(e)}"}


async def handle_get_mt5_terminal_info(
    args: Dict[str, Any], session: Optional[Any] = None, executor: Optional[Any] = None, **kwargs
) -> Dict[str, Any]:
    """Retrieve MetaTrader 5 terminal status, trade permissions (Green/Red button), and broker connection."""
    _ = (args, session, executor, kwargs)
    try:
        port = resolve_port("tool_runtime_port", ToolRuntimePort)
        get_cli = getattr(port, "get_broker_client", None)
        client: Any = get_cli() if callable(get_cli) else None
        if (
            client is not None
            and getattr(client, "_uses_process_isolation", lambda: False)()
            and hasattr(client, "get_terminal_info")
        ):
            term_info: Any = await client.get_terminal_info()
        else:
            term_info = await asyncio.to_thread(port.get_terminal_info)
        if term_info is None:
            return {
                "status": "offline",
                "connected": False,
                "trade_allowed_button": "Merah (Mati)",
                "message": "MT5 terminal not running or not connected via bridge.",
            }

        info_dict = term_info._asdict() if hasattr(term_info, "_asdict") else dict(term_info.__dict__)
        trade_allowed = bool(info_dict.get("trade_allowed", False))
        connected = bool(info_dict.get("connected", False))

        return {
            "status": "online",
            "connected": connected,
            "connection_status": "Terhubung" if connected else "Terputus",
            "trade_allowed": trade_allowed,
            "algo_trading_button": "Hijau (Aktif)" if trade_allowed else "Merah (Mati)",
            "community_account": info_dict.get("community_account", False),
            "company": info_dict.get("company", "Unknown Broker"),
            "name": info_dict.get("name", "MetaTrader 5"),
            "path": info_dict.get("path", ""),
            "data_path": info_dict.get("data_path", ""),
            "ping_last_ms": round(float(info_dict.get("ping_last", 0)) / 1000.0, 2),
        }
    except Exception as e:
        return {"status": "error", "error": f"Terminal info query failed: {str(e)}"}


async def handle_get_mt5_deal_history(
    args: Dict[str, Any], session: Optional[Any] = None, executor: Optional[Any] = None, **kwargs
) -> Dict[str, Any]:
    """Query executed deal history directly from connected MT5 terminal or broker gateway."""
    _ = (session, kwargs)
    settings = getattr(executor, "settings", None) or {}
    client = _resolve_mt5_broker_client(settings)
    if client is None:
        return {"status": "broker_unavailable", "deals": [], "count": 0, "message": "MT5 client unavailable."}

    try:
        if hasattr(client, "ensure_connected") and not await client.ensure_connected():
            return {"status": "broker_unavailable", "deals": [], "count": 0, "message": "MT5 terminal disconnected."}
    except Exception as conn_err:
        return {"status": "error", "error": str(conn_err), "deals": [], "count": 0}

    try:
        days_back = max(1, min(int(args.get("days_back", 30)), 365))
    except TypeError, ValueError:
        days_back = 30
    try:
        limit = max(1, min(int(args.get("limit", 100)), 500))
    except TypeError, ValueError:
        limit = 100

    now_utc = datetime.now(timezone.utc)
    dt_from = _parse_iso_utc(args.get("date_from")) or (now_utc - timedelta(days=days_back))
    dt_to = _parse_iso_utc(args.get("date_to")) or now_utc
    symbol = str(args.get("symbol") or "").strip().upper().replace("/", "") or None
    ticket = args.get("ticket")

    try:
        if hasattr(client, "get_deal_history"):
            raw_deals = await client.get_deal_history(
                ticket=ticket,
                symbol=symbol,
                date_from=dt_from,
                date_to=dt_to,
                as_dicts=True,
            )
        else:
            raw_deals = await resolve_port("broker_gateway_port", BrokerGatewayPort).fetch_terminal_deal_history(
                client,
                broker_ticket=ticket,
                symbol=symbol,
                date_from=dt_from,
                date_to=dt_to,
                as_dicts=True,
            )
    except Exception as exc:
        return {"status": "error", "error": f"MT5 deal query failed: {exc}", "deals": [], "count": 0}

    deals: List[Dict[str, Any]] = [
        d if isinstance(d, dict) else {"raw": redact_sensitive_text(str(d))} for d in (raw_deals or [])
    ]
    total_profit = Decimal("0")
    total_comm = Decimal("0")
    total_swap = Decimal("0")
    total_fee = Decimal("0")
    for d in deals:
        if "comment" in d and isinstance(d["comment"], str):
            d["comment"] = redact_sensitive_text(d["comment"])
        for attr_name, target in (
            ("profit", "profit"),
            ("commission", "comm"),
            ("swap", "swap"),
            ("fee", "fee"),
        ):
            raw_val = d.get(attr_name, 0.0)
            try:
                dec = Decimal(str(raw_val or 0.0))
            except Exception:
                dec = Decimal("0")
            if target == "profit":
                total_profit += dec
            elif target == "comm":
                total_comm += dec
            elif target == "swap":
                total_swap += dec
            else:
                total_fee += dec

    total_count = len(deals)
    truncated = total_count > limit
    displayed = deals[-limit:] if truncated else deals
    net_usd = total_profit + total_comm + total_swap + total_fee

    spill_notice = None
    if truncated or len(json.dumps(displayed, default=str)) > 9000:
        spilled_text, was_spilled = truncate_and_spill_output(
            json.dumps(deals, default=str, indent=2),
            tool_name="get_mt5_deal_history",
            max_chars=9000,
        )
        if was_spilled and "--- [OUTPUT TRUNCATED:" in spilled_text:
            spill_notice = spilled_text.split("--- [OUTPUT TRUNCATED:", 1)[1].split("] ---", 1)[0].strip()

    return {
        "status": "success",
        "symbol_filter": symbol or "ALL",
        "ticket_filter": ticket,
        "date_from": dt_from.isoformat(),
        "date_to": dt_to.isoformat(),
        "total_count": total_count,
        "count": len(displayed),
        "truncated": truncated,
        "spill_info": spill_notice,
        "summary": {
            "total_profit_usd": float(round(total_profit, 2)),
            "total_commission_usd": float(round(total_comm, 2)),
            "total_swap_usd": float(round(total_swap, 2)),
            "total_fee_usd": float(round(total_fee, 2)),
            "net_profit_usd": float(round(net_usd, 2)),
        },
        "deals": displayed,
    }


async def handle_get_mt5_order_history(
    args: Dict[str, Any], session: Optional[Any] = None, executor: Optional[Any] = None, **kwargs
) -> Dict[str, Any]:
    """Query historical orders directly from connected MT5 terminal or broker gateway."""
    _ = (session, kwargs)
    settings = getattr(executor, "settings", None) or {}
    client = _resolve_mt5_broker_client(settings)
    if client is None:
        return {"status": "broker_unavailable", "orders": [], "count": 0, "message": "MT5 client unavailable."}

    try:
        if hasattr(client, "ensure_connected") and not await client.ensure_connected():
            return {"status": "broker_unavailable", "orders": [], "count": 0, "message": "MT5 terminal disconnected."}
    except Exception as conn_err:
        return {"status": "error", "error": str(conn_err), "orders": [], "count": 0}

    try:
        days_back = max(1, min(int(args.get("days_back", 30)), 365))
    except TypeError, ValueError:
        days_back = 30
    try:
        limit = max(1, min(int(args.get("limit", 100)), 500))
    except TypeError, ValueError:
        limit = 100

    now_utc = datetime.now(timezone.utc)
    dt_from = _parse_iso_utc(args.get("date_from")) or (now_utc - timedelta(days=days_back))
    dt_to = _parse_iso_utc(args.get("date_to")) or now_utc
    symbol = str(args.get("symbol") or "").strip().upper().replace("/", "") or None
    ticket = args.get("ticket")

    try:
        if hasattr(client, "get_order_history"):
            raw_orders = await client.get_order_history(
                ticket=ticket,
                symbol=symbol,
                date_from=dt_from,
                date_to=dt_to,
                as_dicts=True,
            )
        else:
            raw_orders = await resolve_port("broker_gateway_port", BrokerGatewayPort).fetch_terminal_order_history(
                client,
                broker_ticket=ticket,
                symbol=symbol,
                date_from=dt_from,
                date_to=dt_to,
                as_dicts=True,
            )
    except Exception as exc:
        return {"status": "error", "error": f"MT5 order history query failed: {exc}", "orders": [], "count": 0}

    orders: List[Dict[str, Any]] = [
        o if isinstance(o, dict) else {"raw": redact_sensitive_text(str(o))} for o in (raw_orders or [])
    ]
    for o in orders:
        if "comment" in o and isinstance(o["comment"], str):
            o["comment"] = redact_sensitive_text(o["comment"])

    total_count = len(orders)
    truncated = total_count > limit
    displayed = orders[-limit:] if truncated else orders
    return {
        "status": "success",
        "symbol_filter": symbol or "ALL",
        "ticket_filter": ticket,
        "date_from": dt_from.isoformat(),
        "date_to": dt_to.isoformat(),
        "total_count": total_count,
        "count": len(displayed),
        "truncated": truncated,
        "orders": displayed,
    }


# =============================================================================
# Tool Registry Bindings
# =============================================================================


@register_tool("compile_mql5_ea", aliases=["compile_ea", "compile_mql5"], category="EXECUTION", parallel_safe=False)
class CompileMql5EaHandler(ToolHandler):
    name = "compile_mql5_ea"
    category = "EXECUTION"
    parallel_safe = False

    async def execute(self, args: Dict[str, Any], session: Any, executor: Optional[Any] = None, **kwargs) -> Any:
        return await handle_compile_mql5_ea(args, session=session, executor=executor, **kwargs)


@register_tool(
    "get_mt5_broker_logs", aliases=["mt5_broker_logs", "read_broker_logs"], category="SYSTEM", parallel_safe=True
)
class GetMt5BrokerLogsHandler(ToolHandler):
    name = "get_mt5_broker_logs"
    category = "SYSTEM"
    parallel_safe = True

    async def execute(self, args: Dict[str, Any], session: Any, executor: Optional[Any] = None, **kwargs) -> Any:
        return await handle_get_mt5_broker_logs(args, session=session, executor=executor, **kwargs)


@register_tool(
    "get_mt5_terminal_info", aliases=["mt5_terminal_info", "algo_trading_status"], category="SYSTEM", parallel_safe=True
)
class GetMt5TerminalInfoHandler(ToolHandler):
    name = "get_mt5_terminal_info"
    category = "SYSTEM"
    parallel_safe = True

    async def execute(self, args: Dict[str, Any], session: Any, executor: Optional[Any] = None, **kwargs) -> Any:
        return await handle_get_mt5_terminal_info(args, session=session, executor=executor, **kwargs)


@register_tool(
    "get_mt5_deal_history",
    aliases=["mt5_deal_history", "mt5_deals", "broker_deal_history"],
    category="POSITION",
    parallel_safe=True,
)
class GetMt5DealHistoryHandler(ToolHandler):
    name = "get_mt5_deal_history"
    category = "POSITION"
    parallel_safe = True

    async def execute(self, args: Dict[str, Any], session: Any, executor: Optional[Any] = None, **kwargs) -> Any:
        return await handle_get_mt5_deal_history(args, session=session, executor=executor, **kwargs)


@register_tool(
    "get_mt5_order_history",
    aliases=["mt5_order_history", "broker_order_history"],
    category="POSITION",
    parallel_safe=True,
)
class GetMt5OrderHistoryHandler(ToolHandler):
    name = "get_mt5_order_history"
    category = "POSITION"
    parallel_safe = True

    async def execute(self, args: Dict[str, Any], session: Any, executor: Optional[Any] = None, **kwargs) -> Any:
        return await handle_get_mt5_order_history(args, session=session, executor=executor, **kwargs)
