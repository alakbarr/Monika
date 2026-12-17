# ==============================================================================
# Package: monika.infrastructure.storage
# File: journal_helper.py
# ==============================================================================

"""
Obsidian Dataview & Spreadsheet Trading Journal Helper.
Formats trading execution records into structured markdown and tabular rows.
"""

from __future__ import annotations

import logging
import math
import os
import re
import tempfile
from datetime import datetime, timezone
from pathlib import Path
from typing import Any, Dict, Optional

import yaml

from monika.core.paths import atomic_write_text

logger = logging.getLogger("TradingAgent.JournalHelper")


def _safe_confidence(raw: Any, default: Optional[float] = None) -> Optional[float]:
    if raw is None or isinstance(raw, bool):
        return default
    try:
        val = float(raw)
        return val if math.isfinite(val) else default
    except TypeError, ValueError:
        return default


def format_dataview_journal(trade_data: Dict[str, Any]) -> str:
    """
    Format trade execution data into an Obsidian Dataview-compatible markdown file
    with standardized YAML frontmatter.
    """
    now = datetime.now(timezone.utc)
    date_str = str(trade_data.get("date") or now.strftime("%Y-%m-%d"))
    time_str = str(trade_data.get("time") or now.strftime("%H:%M:%S UTC"))
    symbol = str(trade_data.get("symbol", "UNKNOWN")).upper()
    action = str(trade_data.get("action", "TRADE")).upper()
    ticket = trade_data.get("ticket", "N/A")
    lot = trade_data.get("volume", trade_data.get("lot_size", 0.0))
    entry = trade_data.get("entry_price", trade_data.get("price", 0.0))
    sl = trade_data.get("stop_loss", 0.0)
    tp = trade_data.get("take_profit", 0.0)
    rr = str(trade_data.get("risk_reward", "1:2.0"))
    conf_val = _safe_confidence(trade_data.get("confidence", 0.8), default=None)
    setup = str(trade_data.get("setup_type", "SMC / Structural Invalidation"))
    thesis = str(trade_data.get("thesis", "Algorithmic multi-agent execution following macroeconomic confluence."))
    status = str(trade_data.get("status", "FILLED"))

    frontmatter = {
        "type": "trading-journal",
        "date": date_str,
        "time": time_str,
        "ticket": ticket,
        "symbol": symbol,
        "action": action,
        "lot_size": lot,
        "entry_price": entry,
        "stop_loss": sl,
        "take_profit": tp,
        "risk_reward": rr,
        "confidence_score": round(conf_val, 4) if conf_val is not None else None,
        "setup_type": setup,
        "status": status,
        "tags": ["trading-journal", symbol.lower(), "monika-agent"],
    }
    yaml_header = yaml.safe_dump(frontmatter, sort_keys=False, allow_unicode=True).rstrip()
    conf_display = f"{conf_val:.2f}" if conf_val is not None else "N/A"

    content = f"""---
{yaml_header}
---

# Trade Record: {action} {symbol} (#{ticket})

## 1. Execution Overview
- **Timestamp**: `{date_str} {time_str}`
- **Symbol**: `{symbol}`
- **Direction**: `{action}`
- **Lot Size**: `{lot}`
- **Entry**: `{entry}`
- **Stop Loss**: `{sl}`
- **Take Profit**: `{tp}`
- **Risk/Reward**: `{rr}`
- **Confidence**: `{conf_display}`

## 2. Analytical Thesis & Confluence
{thesis}

## 3. Post-Trade Review & Empirical Lessons
*(Updated during trade management or upon closure)*
"""
    return content


def format_spreadsheet_row(trade_data: Dict[str, Any]) -> Dict[str, Any]:
    """Format trade record into a dictionary row suitable for Excel or CSV appending."""
    now = datetime.now(timezone.utc)
    return {
        "Date": trade_data.get("date") or now.strftime("%Y-%m-%d"),
        "Time": trade_data.get("time") or now.strftime("%H:%M:%S"),
        "Ticket": trade_data.get("ticket", "N/A"),
        "Symbol": str(trade_data.get("symbol", "")).upper(),
        "Action": str(trade_data.get("action", "")).upper(),
        "Volume": trade_data.get("volume", trade_data.get("lot_size", 0.0)),
        "Entry": trade_data.get("entry_price", trade_data.get("price", 0.0)),
        "SL": trade_data.get("stop_loss", 0.0),
        "TP": trade_data.get("take_profit", 0.0),
        "RR": trade_data.get("risk_reward", "1:2.0"),
        "Setup": trade_data.get("setup_type", "SMC"),
        "Confidence": _safe_confidence(trade_data.get("confidence", 0.8), default=None),
        "Status": trade_data.get("status", "FILLED"),
    }


def _sanitize_path_component(raw: Any, fallback: str) -> str:
    cleaned = re.sub(r"[^A-Za-z0-9._-]+", "_", str(raw or "").strip())
    cleaned = cleaned.replace("..", "_").strip("._-")
    return cleaned or fallback


def _atomic_save_workbook(wb: Any, excel_path: Path) -> None:
    tmp_fd, tmp_name = tempfile.mkstemp(prefix=".journal_", suffix=".xlsx", dir=str(excel_path.parent))
    os.close(tmp_fd)
    tmp_path = Path(tmp_name)
    try:
        wb.save(tmp_path)
        os.replace(tmp_path, excel_path)
    finally:
        if tmp_path.exists():
            try:
                tmp_path.unlink()
            except OSError as exc:
                logger.debug("JournalHelper atomic write temp unlink failed: %s", exc)


def record_trade_to_workspace(settings: Optional[Dict[str, Any]], trade_data: Dict[str, Any]) -> Dict[str, Any]:
    """
    Safely writes trade log to Obsidian vault and appends row to Excel spreadsheet
    if workspace paths are configured. Fail-safe: all exceptions are caught and logged.
    """
    res: Dict[str, Any] = {
        "obsidian_saved": False,
        "excel_saved": False,
        "obsidian_path": None,
        "excel_path": None,
        "error": None,
    }
    ws_config = settings.get("workspace", {}) if isinstance(settings, dict) else {}

    # 1. Obsidian Journaling
    obs_config = ws_config.get("obsidian", {})
    vault_path_raw = obs_config.get("vault_path") or os.environ.get("OBSIDIAN_VAULT_PATH")
    if vault_path_raw and obs_config.get("enabled", True):
        try:
            vault_path = Path(vault_path_raw).expanduser().resolve()
            journal_folder = str(obs_config.get("journal_folder", "Trading/Journal") or "Trading/Journal").lstrip("/\\")
            target_dir = (vault_path / journal_folder).resolve()
            if not target_dir.is_relative_to(vault_path):
                raise ValueError(f"Obsidian journal_folder escapes vault_path: {journal_folder!r}")

            now = datetime.now(timezone.utc)
            date_str = _sanitize_path_component(trade_data.get("date") or now.strftime("%Y-%m-%d"), "unknown-date")
            symbol = _sanitize_path_component(str(trade_data.get("symbol", "TRADE")).upper(), "TRADE")
            ticket = _sanitize_path_component(str(trade_data.get("ticket", "x")).replace("#", ""), "x")
            action = _sanitize_path_component(str(trade_data.get("action", "EXEC")).upper(), "EXEC")

            filename = f"{date_str}-{symbol}-{action}-{ticket}.md"
            file_path = (target_dir / filename).resolve()
            if not file_path.is_relative_to(vault_path):
                raise ValueError(f"Obsidian filename escapes vault_path: {filename!r}")

            target_dir.mkdir(parents=True, exist_ok=True)
            content = format_dataview_journal(trade_data)
            atomic_write_text(file_path, content)
            res["obsidian_saved"] = True
            res["obsidian_path"] = str(file_path)
        except Exception as e:
            logger.warning("Obsidian journal write failed: %s", e)
            res["error"] = f"Obsidian write failed: {e}"

    # 2. Excel Journaling
    excel_config = ws_config.get("excel", {})
    excel_path_raw = excel_config.get("journal_path") or os.environ.get("EXCEL_JOURNAL_PATH")
    if excel_path_raw and excel_config.get("enabled", True):
        try:
            excel_path = Path(excel_path_raw).expanduser().resolve()
            excel_path.parent.mkdir(parents=True, exist_ok=True)

            row_data = format_spreadsheet_row(trade_data)
            now = datetime.now(timezone.utc)
            raw_sheet = str(excel_config.get("sheet_name") or now.strftime("%Y-%m"))
            sheet_name = re.sub(r"[\\/*?:\[\]]+", "_", raw_sheet).strip()[:31] or now.strftime("%Y-%m")

            import pandas as pd

            if excel_path.suffix.lower() == ".csv":
                df = pd.DataFrame([row_data])
                header = not excel_path.exists()
                df.to_csv(excel_path, mode="a", index=False, header=header, encoding="utf-8")
            else:
                if not excel_path.exists():
                    df = pd.DataFrame([row_data])
                    tmp_fd, tmp_name = tempfile.mkstemp(
                        prefix=".journal_init_", suffix=".xlsx", dir=str(excel_path.parent)
                    )
                    os.close(tmp_fd)
                    tmp_path = Path(tmp_name)
                    try:
                        with pd.ExcelWriter(tmp_path, engine="openpyxl") as writer:
                            df.to_excel(writer, sheet_name=sheet_name, index=False)
                        os.replace(tmp_path, excel_path)
                    finally:
                        if tmp_path.exists():
                            try:
                                tmp_path.unlink()
                            except OSError as exc:
                                logger.debug("JournalHelper atomic append temp unlink failed: %s", exc)
                else:
                    import openpyxl

                    wb = openpyxl.load_workbook(excel_path)
                    try:
                        if sheet_name in wb.sheetnames:
                            ws = wb[sheet_name]
                        else:
                            ws = wb.create_sheet(sheet_name)
                            ws.append(list(row_data.keys()))
                        ws.append(list(row_data.values()))
                        _atomic_save_workbook(wb, excel_path)
                    finally:
                        wb.close()
            res["excel_saved"] = True
            res["excel_path"] = str(excel_path)
        except Exception as e:
            logger.warning("Excel journal write failed: %s", e)
            err_msg = f"Excel write failed: {e}"
            res["error"] = f"{res['error']}; {err_msg}" if res.get("error") else err_msg

    return res
