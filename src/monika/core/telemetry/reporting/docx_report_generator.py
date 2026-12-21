"""
Institutional Word (.docx) Portfolio Performance Report Generator for Monika.

Generates beautifully structured Microsoft Word documents containing:
1. Executive Header & Metadata
2. Quantitative Key Performance Indicators (KPI) Table
3. Risk & Drawdown Profile
4. Multi-Asset Attribution Breakdown
5. LLM Synthesis & Strategic Recommendations
"""

import logging
import math
import os
from datetime import datetime, UTC
from typing import Any

logger = logging.getLogger("TradingAgent.DocxReportGenerator")


def _safe_fmt(val: Any, spec: str = ".2f", prefix: str = "", suffix: str = "", default: str = "N/A") -> str:
    """Safely format a metric value, guarding against None, NaN, and type mismatches."""
    if val is None:
        return default
    try:
        val_f = float(val)
        if not math.isfinite(val_f):
            return default
        return f"{prefix}{val_f:{spec}}{suffix}"
    except ValueError, TypeError:
        return default


class DocxReportGenerator:
    """Generates institutional-grade .docx performance tearsheets and summaries."""

    def __init__(self, output_dir: str | None = None):
        if output_dir is None:
            from monika.core.paths import get_data_dir

            output_dir = str(get_data_dir() / "reports")
        self.output_dir = output_dir
        os.makedirs(self.output_dir, exist_ok=True)

    def generate_report(
        self,
        metrics: dict[str, Any],
        narrative_synthesis: str | None = None,
        recommendations: list[str] | None = None,
        title: str = "Monika Quantitative Portfolio Performance Report",
        filename: str | None = None,
    ) -> str:
        """
        Builds and saves a styled Word document.
        Returns the absolute filepath to the created document.
        """
        try:
            import importlib

            docx_mod = importlib.import_module("docx")
            Document = docx_mod.Document
            WD_TABLE_ALIGNMENT = importlib.import_module("docx.enum.table").WD_TABLE_ALIGNMENT
            parse_xml = importlib.import_module("docx.oxml").parse_xml
            nsdecls = importlib.import_module("docx.oxml.ns").nsdecls
            shared_mod = importlib.import_module("docx.shared")
            Inches, Pt, RGBColor = shared_mod.Inches, shared_mod.Pt, shared_mod.RGBColor
        except ImportError as e:
            from monika.core.telemetry.reporting.exceptions import MissingDependencyError

            raise MissingDependencyError(
                f"python-docx is required to generate DOCX reports ({e}). Install with: pip install python-docx"
            ) from e

        doc = Document()

        # Set standard margins
        for section in doc.sections:
            section.top_margin = Inches(1.0)
            section.bottom_margin = Inches(1.0)
            section.left_margin = Inches(1.0)
            section.right_margin = Inches(1.0)

        # Title
        title_p = doc.add_paragraph()
        title_p.paragraph_format.space_before = Pt(0)
        title_p.paragraph_format.space_after = Pt(4)
        run_title = title_p.add_run(title)
        run_title.font.name = "Calibri"
        run_title.font.size = Pt(22)
        run_title.font.bold = True
        run_title.font.color.rgb = RGBColor(16, 44, 87)  # Deep Institutional Blue

        # Subtitle / Metadata
        sub_p = doc.add_paragraph()
        sub_p.paragraph_format.space_after = Pt(18)
        now_str = datetime.now(UTC).strftime("%Y-%m-%d %H:%M UTC")
        run_sub = sub_p.add_run(f"System: Monika MT5 Autonomous Agent Harness | Generated: {now_str}")
        run_sub.font.name = "Calibri"
        run_sub.font.size = Pt(10)
        run_sub.font.italic = True
        run_sub.font.color.rgb = RGBColor(100, 110, 125)

        # Section 1: Executive KPI Summary
        h1 = doc.add_heading("1. Executive Performance Summary", level=1)
        h1.paragraph_format.space_before = Pt(12)
        h1.paragraph_format.space_after = Pt(6)

        kpis = [
            (
                "Initial Equity",
                _safe_fmt(metrics.get("initial_equity"), ",.2f", prefix="$", default="$10,000.00"),
                "Total Net PnL",
                _safe_fmt(metrics.get("total_net_pnl"), "+,.2f", prefix="$", default="$0.00"),
            ),
            (
                "Final Equity",
                _safe_fmt(metrics.get("final_equity"), ",.2f", prefix="$", default="$10,000.00"),
                "Total Return",
                _safe_fmt(metrics.get("total_return_pct"), "+.2f", suffix="%", default="0.00%"),
            ),
            (
                "Annualized Sharpe",
                _safe_fmt(metrics.get("annualized_sharpe"), ".2f", default="0.00"),
                "Win Rate",
                _safe_fmt(metrics.get("win_rate_pct"), ".1f", suffix="%", default="0.0%"),
            ),
            (
                "Profit Factor",
                _safe_fmt(metrics.get("profit_factor"), ".2f", default="0.00"),
                "Max Drawdown",
                _safe_fmt(metrics.get("max_drawdown_pct"), ".2f", suffix="%", default="0.00%"),
            ),
            (
                "Total Trades",
                str(metrics.get("total_trades") if metrics.get("total_trades") is not None else 0),
                "Trade Expectancy",
                _safe_fmt(metrics.get("expectancy_r"), "+.2f", suffix=" R", default="0.00 R"),
            ),
        ]

        table = doc.add_table(rows=1, cols=4)
        table.alignment = WD_TABLE_ALIGNMENT.CENTER
        hdr_cells = table.rows[0].cells
        headers = ["Metric", "Value", "Metric", "Value"]
        for idx, text in enumerate(headers):
            hdr_cells[idx].text = text
            hdr_cells[idx].paragraphs[0].runs[0].font.bold = True
            hdr_cells[idx].paragraphs[0].runs[0].font.color.rgb = RGBColor(255, 255, 255)
            shading = parse_xml(f'<w:shd {nsdecls("w")} w:fill="102C57"/>')
            hdr_cells[idx]._tc.get_or_add_tcPr().append(shading)

        for m1_label, m1_val, m2_label, m2_val in kpis:
            row_cells = table.add_row().cells
            row_cells[0].text = m1_label
            row_cells[1].text = m1_val
            row_cells[2].text = m2_label
            row_cells[3].text = m2_val
            for cell in row_cells:
                cell.paragraphs[0].runs[0].font.size = Pt(9.5)

        # Section 2: Narrative Synthesis
        if narrative_synthesis:
            h2 = doc.add_heading("2. Qualitative Market & Execution Synthesis", level=1)
            h2.paragraph_format.space_before = Pt(14)
            h2.paragraph_format.space_after = Pt(6)
            for paragraph_text in narrative_synthesis.split("\n\n"):
                if paragraph_text.strip():
                    p = doc.add_paragraph(paragraph_text.strip())
                    p.paragraph_format.space_after = Pt(6)
                    p.paragraph_format.line_spacing = 1.15

        # Section 3: Recommendations & Risk Governance
        if recommendations:
            h3 = doc.add_heading("3. Strategic Directives & Risk Governance", level=1)
            h3.paragraph_format.space_before = Pt(14)
            h3.paragraph_format.space_after = Pt(6)
            for rec in recommendations:
                bp = doc.add_paragraph(rec, style="List Bullet")
                bp.paragraph_format.space_after = Pt(3)

        # Section 4: Compliance & Disclaimer
        h4 = doc.add_heading("4. Operational Disclaimer", level=1)
        h4.paragraph_format.space_before = Pt(14)
        h4.paragraph_format.space_after = Pt(4)
        disc_p = doc.add_paragraph(
            "This report is algorithmically generated by the Monika Autonomous Trading Agent for research, "
            "evaluation, and portfolio supervision purposes only. Quantitative past performance is not guarantee of future return. "
            "All risk gates and hard drawdown limits are deterministically enforced."
        )
        disc_p.runs[0].font.size = Pt(8.5)
        disc_p.runs[0].font.italic = True
        disc_p.runs[0].font.color.rgb = RGBColor(120, 120, 120)

        # Save File (locked to output_dir with flat basename & .docx extension allowlist)
        if not filename:
            timestamp = datetime.now(UTC).strftime("%Y%m%d_%H%M%S")
            filename = f"monika_performance_report_{timestamp}.docx"
        safe_name = os.path.basename(str(filename).strip())
        if not safe_name or safe_name in (".", "..") or safe_name != str(filename).strip():
            raise ValueError(f"Invalid report filename (path traversal rejected): {filename!r}")
        if not safe_name.lower().endswith(".docx"):
            raise ValueError(f"Invalid report extension (must be .docx): {safe_name!r}")
        from pathlib import Path
        from monika.core.security.terminal_guard import assert_safe_write_path

        base_dir = Path(self.output_dir).resolve()
        target_path = (base_dir / safe_name).resolve()
        if not target_path.is_relative_to(base_dir):
            raise ValueError(f"Report path escapes output directory: {target_path}")
        assert_safe_write_path(str(target_path))
        doc.save(str(target_path))
        logger.info(f"Docx report successfully saved to {target_path}")
        return str(target_path)
