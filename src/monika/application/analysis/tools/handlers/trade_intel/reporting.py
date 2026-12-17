# ==============================================================================
# File: analysis/tools/handlers/trade_intel/reporting.py
# ==============================================================================

"""
Trade export (Excel/Docx/Pptx/Tearsheet) and journal/log handlers.
"""

from __future__ import annotations

import asyncio
import logging
import os
from datetime import datetime, timezone
from pathlib import Path
from typing import Any, Dict, Optional

import monika.core.primitives.clock as clock
from monika.application.analysis.tools.base_handler import ToolHandler
from monika.application.analysis.tools.handlers.trade_intel.base import logger
from monika.application.analysis.tools.registry import register_tool
from monika.domain.ports.tool_trade_intel_store_port import ToolTradeIntelStorePort


def _store() -> ToolTradeIntelStorePort:
    from monika.application.bootstrap import resolve_port

    return resolve_port("tool_trade_intel_store", ToolTradeIntelStorePort)


def _resolve_safe_report_path(
    raw_filename: Optional[str],
    *,
    default_filename: str,
    allowed_exts: tuple[str, ...],
) -> tuple[str, str]:
    """Resolve a flat, traversal-safe report path strictly inside the canonical reports directory."""
    from monika.core.security.terminal_guard import assert_safe_write_path

    data_root = os.environ.get("MONIKA_DATA_DIR")
    reports_dir = (Path(data_root) / "reports") if data_root else Path("data/reports")
    base_dir = reports_dir.resolve()
    base_dir.mkdir(parents=True, exist_ok=True)

    candidate = str(raw_filename or default_filename).strip()
    safe_name = os.path.basename(candidate)
    if not safe_name or safe_name in (".", "..") or safe_name != candidate:
        raise ValueError(f"Invalid report filename (path traversal rejected): {candidate!r}")
    if not any(safe_name.lower().endswith(ext) for ext in allowed_exts):
        raise ValueError(f"Invalid report extension for '{safe_name}'; allowed: {allowed_exts}")

    target_path = (base_dir / safe_name).resolve()
    if not target_path.is_relative_to(base_dir):
        raise ValueError(f"Report path escapes reports directory: {target_path}")
    assert_safe_write_path(str(target_path))
    return str(target_path), safe_name


async def handle_export_trades_to_excel(
    args: dict, session: Optional[Any] = None, executor: Optional[Any] = None, **kwargs
) -> dict:
    """Exports trading history (live positions and paper trades) to an Excel (.xlsx) file."""
    import pandas as pd

    limit = int(args.get("limit", 500))

    trade_rows = []
    if session:
        store = _store()
        # 1. Closed Live Positions (exclude paper rows to prevent duplicate rows)
        positions: list[Any] = await store.list_position_history(
            tx=session,
            status="closed",
            is_paper=False,
            order_by_closed=True,
            limit=limit,
        )
        for p in positions:
            trade_rows.append(
                {
                    "Source": "Live MT5",
                    "Ticket": p.mt5_ticket or p.id,
                    "Symbol": p.symbol,
                    "Direction": p.direction,
                    "Volume": p.volume,
                    "Open Time": p.opened_at.isoformat() if p.opened_at else "",
                    "Close Time": p.closed_at.isoformat() if p.closed_at else "",
                    "Entry Price": p.entry_price,
                    "Exit Price": p.exit_price,
                    "Stop Loss": p.stop_loss,
                    "Take Profit": p.take_profit,
                    "PnL ($)": p.pnl,
                    "PnL (%)": p.pnl_pct,
                    "Holding (Hrs)": round((p.closed_at - p.opened_at).total_seconds() / 3600, 2)
                    if p.closed_at and p.opened_at
                    else 0.0,
                    "Exit Reason": p.exit_reason or "closed",
                }
            )

        # 2. Paper Trades
        papers: list[Any] = await store.list_closed_paper_trades(tx=session, limit=limit)
        for pt in papers:
            trade_rows.append(
                {
                    "Source": "Paper Trading",
                    "Ticket": f"paper_{pt.id}",
                    "Symbol": pt.symbol,
                    "Direction": pt.direction,
                    "Volume": pt.lot_size or 0.01,
                    "Open Time": pt.opened_at.isoformat() if pt.opened_at else "",
                    "Close Time": pt.closed_at.isoformat() if pt.closed_at else "",
                    "Entry Price": pt.entry_price,
                    "Exit Price": pt.exit_price,
                    "Stop Loss": pt.stop_loss,
                    "Take Profit": pt.take_profit,
                    "PnL ($)": pt.pnl_usd or 0.0,
                    "PnL (%)": pt.pnl_pct or 0.0,
                    "Holding (Hrs)": round(pt.holding_hours or 0.0, 2),
                    "Exit Reason": pt.exit_reason or "closed",
                }
            )

    if not trade_rows:
        return {"status": "empty", "message": "No closed trade records found to export."}

    df = pd.DataFrame(trade_rows)
    default_name = f"monika_trades_journal_{datetime.now(timezone.utc).strftime('%Y%m%d_%H%M%S')}.xlsx"

    try:
        abs_path, filename = _resolve_safe_report_path(
            args.get("filename"),
            default_filename=default_name,
            allowed_exts=(".xlsx",),
        )
        # Calculate Executive KPIs
        total_trades = len(df)
        wins = df[df["PnL ($)"] > 0]
        losses = df[df["PnL ($)"] < 0]
        win_rate = round((len(wins) / total_trades) * 100.0, 1) if total_trades > 0 else 0.0
        tot_pnl = round(df["PnL ($)"].sum(), 2)
        gross_profit = float(sum(wins["PnL ($)"]))
        gross_loss = abs(float(sum(losses["PnL ($)"])))
        profit_factor = round(gross_profit / gross_loss, 2) if gross_loss > 0 else 999.0
        avg_win = round(wins["PnL ($)"].mean(), 2) if len(wins) > 0 else 0.0
        avg_loss = round(losses["PnL ($)"].mean(), 2) if len(losses) > 0 else 0.0
        top_symbol = df["Symbol"].value_counts().index[0] if "Symbol" in df.columns and not df.empty else "N/A"

        kpi_df = pd.DataFrame(
            [
                {"Metric": "Total Trades Executed", "Value": total_trades},
                {"Metric": "Win Rate (%)", "Value": f"{win_rate}%"},
                {"Metric": "Total Realized PnL ($)", "Value": f"${tot_pnl:,.2f}"},
                {"Metric": "Profit Factor", "Value": profit_factor},
                {"Metric": "Average Win ($)", "Value": f"${avg_win:,.2f}"},
                {"Metric": "Average Loss ($)", "Value": f"${avg_loss:,.2f}"},
                {"Metric": "Most Active Symbol", "Value": top_symbol},
                {"Metric": "Export Timestamp (UTC)", "Value": datetime.now(timezone.utc).strftime("%Y-%m-%d %H:%M:%S")},
            ]
        )

        def _write_excel() -> None:
            with pd.ExcelWriter(abs_path, engine="openpyxl") as writer:
                kpi_df.to_excel(writer, sheet_name="Executive_KPIs", index=False)
                df.to_excel(writer, sheet_name="Trade_Journal", index=False)

        await asyncio.to_thread(_write_excel)

        if executor and hasattr(executor, "add_pending_file"):
            executor.add_pending_file(
                file_path=abs_path,
                filename=filename,
                caption=f"Jurnal Trading & Executive KPIs ({total_trades} transaksi)",
            )
        return {
            "status": "success",
            "total_records": len(trade_rows),
            "filepath": abs_path,
            "filename": filename,
            "delivered_as_document": True if (executor and hasattr(executor, "add_pending_file")) else False,
        }
    except Exception as e:
        return {"status": "error", "error": f"Failed writing Excel file: {e}"}


@register_tool(
    "export_trades_to_excel",
    aliases=["export_excel", "generate_excel_journal"],
    category="REPORTING",
    parallel_safe=False,
)
class ExportTradesToExcelHandler(ToolHandler):
    name = "export_trades_to_excel"
    category = "REPORTING"
    parallel_safe = False

    async def execute(self, args: Dict[str, Any], session: Any, executor: Optional[Any] = None, **kwargs) -> Any:
        return await handle_export_trades_to_excel(args, session=session, executor=executor, **kwargs)


def _resolve_existing_abspath(path: str) -> Optional[str]:
    return os.path.abspath(path) if os.path.exists(path) else None


async def _deliver_pending_report_file(*, executor: Any, filepath: Any, caption: str) -> None:
    if executor and hasattr(executor, "add_pending_file") and filepath:
        abs_path = await asyncio.to_thread(_resolve_existing_abspath, str(filepath))
        if abs_path:
            executor.add_pending_file(
                file_path=abs_path,
                filename=os.path.basename(abs_path),
                caption=caption,
            )


async def handle_generate_docx_report(args: dict, session: Optional[Any] = None, **kwargs) -> dict:
    """Generates an institutional Microsoft Word (.docx) portfolio performance report."""
    from monika.core.telemetry.reporting.docx_report_generator import DocxReportGenerator
    from monika.core.telemetry.reporting.tearsheet_generator import QuantTearsheetGenerator

    trades = []
    if session:
        report_limit = max(1, min(int(args.get("limit", 1000) or 1000), 5000))
        papers: list[Any] = await _store().list_closed_paper_trades(tx=session, limit=report_limit)
        for pt in papers:
            trades.append(
                {
                    "symbol": pt.symbol,
                    "pnl_pct": pt.pnl_pct or 0.0,
                    "pnl_usd": pt.pnl_usd or 0.0,
                    "opened_at": pt.opened_at,
                    "closed_at": pt.closed_at,
                    "exit_reason": pt.exit_reason or "tp_hit",
                }
            )

    metrics_res = QuantTearsheetGenerator.generate_from_trades(
        trades=trades, initial_equity=float(args.get("initial_equity", 10000.0))
    )
    metrics_dict = metrics_res.to_dict()

    narrative = (
        args.get("narrative")
        or "During the recent trading cycle, Monika systematically executed Smart Money Concepts (SMC) order-block and liquidity sweep setups while enforcing strict 10-layer RiskGate compliance."
    )
    recommendations = args.get("recommendations") or [
        "Maintain current conservative Kelly sizing across high-volatility sessions.",
        "Ensure news event proximity filters continue to isolate high-impact FOMC/NFP releases.",
    ]

    default_name = f"monika_performance_report_{datetime.now(timezone.utc).strftime('%Y%m%d_%H%M%S')}.docx"
    try:
        safe_path, safe_name = _resolve_safe_report_path(
            args.get("filename"),
            default_filename=default_name,
            allowed_exts=(".docx",),
        )
    except Exception as e:
        return {"status": "error", "error": str(e)}

    docx_gen = DocxReportGenerator(output_dir=str(Path(safe_path).parent))
    filepath = await asyncio.to_thread(
        docx_gen.generate_report,
        metrics=metrics_dict,
        narrative_synthesis=narrative,
        recommendations=recommendations,
        title=args.get("title", "Monika Quantitative Portfolio Performance Report"),
        filename=safe_name,
    )
    executor = kwargs.get("executor")
    await _deliver_pending_report_file(
        executor=executor,
        filepath=filepath,
        caption=args.get("title", "Portfolio Performance Report (.docx)"),
    )
    return {
        "status": "success",
        "filepath": filepath,
        "metrics": metrics_dict,
        "delivered_as_document": True if (executor and hasattr(executor, "add_pending_file")) else False,
    }


@register_tool(
    "generate_docx_report", aliases=["generate_word_report", "export_docx"], category="REPORTING", parallel_safe=False
)
class GenerateDocxReportHandler(ToolHandler):
    name = "generate_docx_report"
    category = "REPORTING"
    parallel_safe = False

    async def execute(self, args: Dict[str, Any], session: Any, executor: Optional[Any] = None, **kwargs) -> Any:
        return await handle_generate_docx_report(args, session=session, executor=executor, **kwargs)


async def handle_generate_pptx_deck(args: dict, session: Optional[Any] = None, **kwargs) -> dict:
    """Generates an institutional Microsoft PowerPoint (.pptx) pitch and performance deck."""
    from monika.core.telemetry.reporting.pptx_deck_generator import PptxDeckGenerator
    from monika.core.telemetry.reporting.tearsheet_generator import QuantTearsheetGenerator

    trades = []
    if session:
        report_limit = max(1, min(int(args.get("limit", 1000) or 1000), 5000))
        papers: list[Any] = await _store().list_closed_paper_trades(tx=session, limit=report_limit)
        for pt in papers:
            trades.append(
                {
                    "symbol": pt.symbol,
                    "pnl_pct": pt.pnl_pct or 0.0,
                    "pnl_usd": pt.pnl_usd or 0.0,
                    "opened_at": pt.opened_at,
                    "closed_at": pt.closed_at,
                }
            )

    metrics_res = QuantTearsheetGenerator.generate_from_trades(
        trades=trades, initial_equity=float(args.get("initial_equity", 10000.0))
    )

    default_name = f"monika_pitch_deck_{datetime.now(timezone.utc).strftime('%Y%m%d_%H%M%S')}.pptx"
    try:
        safe_path, safe_name = _resolve_safe_report_path(
            args.get("filename"),
            default_filename=default_name,
            allowed_exts=(".pptx",),
        )
    except Exception as e:
        return {"status": "error", "error": str(e)}

    deck_gen = PptxDeckGenerator(output_dir=str(Path(safe_path).parent))
    filepath = await asyncio.to_thread(
        deck_gen.generate_pitch_deck,
        metrics=metrics_res.to_dict(),
        title=args.get("title", "Monika Autonomous Trading Agent"),
        subtitle=args.get("subtitle", "Quantitative Multi-Agent Architecture & Performance Deck"),
        filename=safe_name,
    )
    executor = kwargs.get("executor")
    await _deliver_pending_report_file(
        executor=executor,
        filepath=filepath,
        caption=args.get("title", "Executive Pitch Deck (.pptx)"),
    )
    return {
        "status": "success",
        "filepath": filepath,
        "delivered_as_document": True if (executor and hasattr(executor, "add_pending_file")) else False,
    }


@register_tool(
    "generate_pptx_deck", aliases=["generate_powerpoint_deck", "export_pptx"], category="REPORTING", parallel_safe=False
)
class GeneratePptxDeckHandler(ToolHandler):
    name = "generate_pptx_deck"
    category = "REPORTING"
    parallel_safe = False

    async def execute(self, args: Dict[str, Any], session: Any, executor: Optional[Any] = None, **kwargs) -> Any:
        return await handle_generate_pptx_deck(args, session=session, executor=executor, **kwargs)


async def handle_generate_tearsheet_report(args: dict, session: Optional[Any] = None, **kwargs) -> dict:
    """Generates an institutional PDF / HTML quantitative tearsheet report."""
    from monika.core.telemetry.reporting.tearsheet_generator import QuantTearsheetGenerator

    trades = []
    if session:
        report_limit = max(1, min(int(args.get("limit", 1000) or 1000), 5000))
        papers: list[Any] = await _store().list_closed_paper_trades(tx=session, limit=report_limit)
        for pt in papers:
            trades.append(
                {
                    "symbol": pt.symbol,
                    "pnl_pct": pt.pnl_pct or 0.0,
                    "pnl_usd": pt.pnl_usd or 0.0,
                    "opened_at": pt.opened_at,
                    "closed_at": pt.closed_at,
                }
            )

    metrics_res = QuantTearsheetGenerator.generate_from_trades(
        trades=trades, initial_equity=float(args.get("initial_equity", 10000.0))
    )

    format_type = str(args.get("format", "html")).lower()
    ts_now = int(clock.now().timestamp())
    ext = "pdf" if format_type == "pdf" else "html"
    out_path, _ = _resolve_safe_report_path(
        None,
        default_filename=f"tearsheet_{ts_now}.{ext}",
        allowed_exts=(".pdf", ".html"),
    )
    html_title = args.get("title", "Monika Quantitative Performance Tearsheet")
    html_content = metrics_res.to_standalone_html(title=html_title)

    if format_type == "pdf":
        try:
            from weasyprint import HTML

            await asyncio.to_thread(HTML(string=html_content).write_pdf, out_path)
        except Exception:
            out_path = out_path.replace(".pdf", ".html")
            await asyncio.to_thread(Path(out_path).write_text, html_content, encoding="utf-8")
    else:
        await asyncio.to_thread(Path(out_path).write_text, html_content, encoding="utf-8")

    executor = kwargs.get("executor")
    if executor and hasattr(executor, "add_pending_file"):
        executor.add_pending_file(
            file_path=out_path, filename=os.path.basename(out_path), caption="Institutional Performance Tearsheet"
        )

    return {
        "status": "success",
        "filepath": out_path,
        "metrics": metrics_res.to_dict(),
    }


@register_tool(
    "generate_tearsheet_report",
    aliases=["generate_pdf_report", "export_tearsheet"],
    category="REPORTING",
    parallel_safe=False,
)
class GenerateTearsheetReportHandler(ToolHandler):
    name = "generate_tearsheet_report"
    category = "REPORTING"
    parallel_safe = False

    async def execute(self, args: Dict[str, Any], session: Any, executor: Optional[Any] = None, **kwargs) -> Any:
        return await handle_generate_tearsheet_report(args, session=session, executor=executor, **kwargs)


async def handle_export_dataset_file(args: dict, session: Optional[Any] = None, **kwargs) -> dict:
    """Exports database tables and decisions into CSV or Apache Parquet format."""
    import re

    raw_table = str(args.get("table_name", "paper_trades")).lower().strip()
    table_name = re.sub(r"[^a-z0-9_]", "", raw_table) or "paper_trades"
    format_type = "parquet" if str(args.get("format", "csv")).lower().strip() in ("parquet", "pq") else "csv"
    ts_now = int(clock.now().timestamp())
    out_path, _ = _resolve_safe_report_path(
        None,
        default_filename=f"{table_name}_{ts_now}.{format_type}",
        allowed_exts=(".csv", ".parquet"),
    )

    if not session:
        return {"error": "Database session required for export_dataset_file"}

    import pandas as pd

    data = await _store().export_named_dataset_rows(tx=session, table_name=table_name, limit=2000)

    df = pd.DataFrame(data)
    if format_type == "parquet":
        try:
            await asyncio.to_thread(df.to_parquet, out_path)
        except Exception:
            out_path = out_path.replace(".parquet", ".csv")
            await asyncio.to_thread(df.to_csv, out_path, index=False)
    else:
        await asyncio.to_thread(df.to_csv, out_path, index=False)

    executor = kwargs.get("executor")
    if executor and hasattr(executor, "add_pending_file"):
        executor.add_pending_file(
            file_path=out_path, filename=os.path.basename(out_path), caption=f"Dataset Export: {table_name}"
        )

    return {
        "status": "success",
        "filepath": out_path,
        "row_count": len(df),
        "format": format_type,
    }


@register_tool(
    "export_dataset_file", aliases=["export_parquet", "export_table_data"], category="REPORTING", parallel_safe=False
)
class ExportDatasetFileHandler(ToolHandler):
    name = "export_dataset_file"
    category = "REPORTING"
    parallel_safe = False

    async def execute(self, args: Dict[str, Any], session: Any, executor: Optional[Any] = None, **kwargs) -> Any:
        return await handle_export_dataset_file(args, session=session, executor=executor, **kwargs)


async def handle_add_journal_entry(
    args: dict, session: Optional[Any] = None, executor: Optional[Any] = None, **kwargs
) -> dict:
    """Adds a qualitative trader journal / psychology reflection entry."""
    effective_session = session or getattr(executor, "session", None)
    if not effective_session:
        return {"status": "error", "error": "No database session available"}

    content = args.get("content") or args.get("notes") or args.get("text")
    if not content:
        return {"status": "error", "error": "Journal content required"}

    symbol = args.get("symbol")
    clean_sym = symbol.strip().upper().replace("/", "") if symbol else None
    sentiment_tag = str(args.get("sentiment_tag") or args.get("tag") or "discipline").lower().strip()
    ticket_ref = args.get("ticket") or args.get("ticket_ref")
    try:
        t_ref = int(ticket_ref) if ticket_ref else None
    except Exception:
        t_ref = None

    user_id = str(getattr(executor, "user_id", "default") or "default")
    entry: Any = await _store().create_journal_entry(
        tx=effective_session,
        user_id=user_id,
        content=str(content),
        symbol=clean_sym,
        sentiment_tag=sentiment_tag,
        broker_ticket_ref=t_ref,
    )

    return {
        "status": "success",
        "entry_id": entry.id,
        "message": f"Catatan jurnal trader tersimpan (ID: #{entry.id}, tag: [{sentiment_tag}])",
    }


@register_tool(
    "add_journal_entry", aliases=["record_journal", "log_psychology"], category="ANALYSIS", parallel_safe=False
)
class AddJournalEntryHandler(ToolHandler):
    name = "add_journal_entry"
    category = "ANALYSIS"
    parallel_safe = False

    async def execute(self, args: Dict[str, Any], session: Any, executor: Optional[Any] = None, **kwargs) -> Any:
        return await handle_add_journal_entry(args, session=session, executor=executor, **kwargs)


async def handle_get_journal_entries(
    args: dict, session: Optional[Any] = None, executor: Optional[Any] = None, **kwargs
) -> dict:
    """Retrieves qualitative trader journal entries and reflections."""
    effective_session = session or getattr(executor, "session", None)
    if not effective_session:
        return {"status": "error", "entries": []}

    limit = int(args.get("limit", 20))
    symbol = args.get("symbol")
    tag = args.get("sentiment_tag") or args.get("tag")

    clean_sym = symbol.strip().upper().replace("/", "") if symbol else None
    clean_tag = str(tag).lower().strip() if tag else None
    rows: list[Any] = await _store().list_journal_entries(
        tx=effective_session,
        symbol=clean_sym,
        sentiment_tag=clean_tag,
        limit=limit,
    )
    entries = [
        {
            "id": r.id,
            "timestamp": r.timestamp.isoformat() if r.timestamp else None,
            "symbol": r.symbol,
            "sentiment_tag": r.sentiment_tag,
            "content": r.content,
            "ticket_ref": r.ticket_ref,
        }
        for r in rows
    ]
    return {
        "status": "success",
        "count": len(entries),
        "entries": entries,
    }


@register_tool(
    "get_journal_entries", aliases=["read_journal", "get_psychology_notes"], category="ANALYSIS", parallel_safe=True
)
class GetJournalEntriesHandler(ToolHandler):
    name = "get_journal_entries"
    category = "ANALYSIS"
    parallel_safe = True

    async def execute(self, args: Dict[str, Any], session: Any, executor: Optional[Any] = None, **kwargs) -> Any:
        return await handle_get_journal_entries(args, session=session, executor=executor, **kwargs)


async def handle_read_system_logs(
    args: dict, session: Optional[Any] = None, executor: Optional[Any] = None, **kwargs
) -> dict:
    """Reads system runtime and activity logs safely via LogStreamService with redaction & injection filtering."""
    import re

    from monika.application.services.log_stream_service import LogStreamService
    from monika.core.paths import get_logs_dir, get_repo_root
    from monika.core.security.log_redactor import redact_sensitive_text
    from monika.core.security.prompt_injection_scanner import PromptInjectionScanner

    def _sanitize_line(text: str) -> str:
        return PromptInjectionScanner.sanitize_or_block(redact_sensitive_text(text), source="system_logs")

    effective_session = session or getattr(executor, "session", None)
    limit = min(2000, max(1, int(args.get("lines") or args.get("limit") or 50)))
    category = args.get("category")
    search = str(args.get("filter_query") or args.get("search") or "").strip()
    source = str(args.get("source") or "").lower().strip()
    raw_file_name = args.get("file_name") or args.get("filename")
    min_level = str(args.get("min_level") or "DEBUG")
    default_repo_logs = (get_repo_root() / "logs").resolve()
    logs_dir = get_logs_dir().resolve()
    cwd_logs = (Path.cwd() / "logs").resolve()
    if logs_dir == default_repo_logs and Path.cwd().resolve() != get_repo_root().resolve() and cwd_logs.is_dir():
        logs_dir = cwd_logs

    async def _read_file_entries() -> Optional[dict]:
        try:
            stream_limit = 1000 if search else min(limit, 1000)
            res = await LogStreamService.read_recent_lines(
                filename=str(raw_file_name) if raw_file_name else None,
                min_level=min_level,
                limit=stream_limit,
                allowed_dir=logs_dir,
            )
        except (PermissionError, ValueError) as sec_err:
            return {
                "status": "error",
                "error": str(sec_err),
                "count": 0,
                "total_count": 0,
                "limit": limit,
                "truncated": False,
                "logs": [],
            }
        except Exception as read_err:
            logger.warning(f"Error reading log stream: {read_err}")
            return None

        raw_val = res.get("lines") if isinstance(res, dict) else None
        raw_entries: list[Any] = raw_val if isinstance(raw_val, list) else []
        lines_text = [str(e.get("line") or "").strip() for e in raw_entries if isinstance(e, dict)]
        if search:
            try:
                pattern = (
                    re.compile(re.escape(search), re.IGNORECASE)
                    if not any(c in search for c in "|[]*")
                    else re.compile(search, re.IGNORECASE)
                )
                matched = [ln for ln in lines_text if pattern.search(ln)]
            except re.error:
                matched = [ln for ln in lines_text if search.lower() in ln.lower()]
        else:
            matched = lines_text

        if not matched and not raw_file_name and source != "file":
            return None

        safe_logs = [{"line": _sanitize_line(ln)} for ln in matched[-limit:]]
        return {
            "status": "success",
            "source": "file",
            "file_path": str(logs_dir / str((res or {}).get("file") or "monika.log")),
            "count": len(safe_logs),
            "total_count": len(matched),
            "limit": limit,
            "truncated": len(matched) > len(safe_logs),
            "logs": safe_logs,
        }

    # If source is explicitly file, file_name is specified, or search includes ERROR/WARNING, prioritize physical file
    if (
        raw_file_name
        or source == "file"
        or (search and any(w in search.upper() for w in ["ERROR", "WARN", "FAIL", "EXCEPTION"]))
    ):
        file_res = await _read_file_entries()
        if file_res is not None:
            return file_res

    logs: list[dict[str, Any]] = []
    db_truncated = False
    if effective_session and source != "file":
        categories = [str(category).lower().strip()] if category and category != "all" else None
        try:
            raw_rows: list[Any] = list(
                await _store().list_activity_logs(
                    tx=effective_session,
                    limit=limit + 1,
                    categories=categories,
                    search=search or None,
                )
            )
            db_truncated = len(raw_rows) > limit
            for r in raw_rows[:limit]:
                logs.append(
                    {
                        "id": r.id,
                        "timestamp": r.timestamp.isoformat() if r.timestamp else None,
                        "category": r.category,
                        "actor": _sanitize_line(str(r.actor or "")),
                        "description": _sanitize_line(str(r.description or "")),
                    }
                )
        except Exception as db_err:
            logger.debug(f"DB log query note: {db_err}")

    if not logs:
        file_res = await _read_file_entries()
        if file_res is not None:
            return file_res

    return {
        "status": "success",
        "source": "file" if not effective_session or source == "file" else "db_activity_log",
        "count": len(logs),
        "total_count": len(logs),
        "limit": limit,
        "truncated": db_truncated,
        "logs": logs,
    }


@register_tool("read_system_logs", aliases=["get_system_logs", "view_logs"], category="SYSTEM", parallel_safe=True)
class ReadSystemLogsHandler(ToolHandler):
    name = "read_system_logs"
    category = "SYSTEM"
    parallel_safe = True

    async def execute(self, args: Dict[str, Any], session: Any, executor: Optional[Any] = None, **kwargs) -> Any:
        return await handle_read_system_logs(args, session=session, executor=executor, **kwargs)


__all__ = [
    "handle_export_trades_to_excel",
    "ExportTradesToExcelHandler",
    "handle_generate_docx_report",
    "GenerateDocxReportHandler",
    "handle_generate_pptx_deck",
    "GeneratePptxDeckHandler",
    "handle_generate_tearsheet_report",
    "GenerateTearsheetReportHandler",
    "handle_export_dataset_file",
    "ExportDatasetFileHandler",
    "handle_add_journal_entry",
    "AddJournalEntryHandler",
    "handle_get_journal_entries",
    "GetJournalEntriesHandler",
    "handle_read_system_logs",
    "ReadSystemLogsHandler",
]
