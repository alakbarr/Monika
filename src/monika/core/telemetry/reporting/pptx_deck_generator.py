"""
Institutional PowerPoint (.pptx) Pitch Deck & Performance Slide Generator for Monika.

Generates presentation decks for investors and quantitative review meetings:
Slide 1: Title & Vision (Monika Autonomous Trading Agent Harness)
Slide 2: Core Philosophy & Architecture (AI Proposes, Mechanical Fortress Disposes)
Slide 3: Quantitative Performance & Key Metrics
Slide 4: Risk Governance & Fortress Mechanics (10-Layer RiskGate)
Slide 5: Multi-Asset Execution & SMC Edge
Slide 6: Conclusion & Research Disclaimer
"""

import logging
import math
import os
from datetime import datetime, UTC
from typing import Any

from monika.core.config.risk_defaults import DEFAULT_MAX_DAILY_DRAWDOWN_PERCENT

logger = logging.getLogger("TradingAgent.PptxDeckGenerator")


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


class PptxDeckGenerator:
    """Generates PowerPoint presentation slide decks for Monika portfolio pitch and review."""

    def __init__(self, output_dir: str | None = None):
        if output_dir is None:
            from monika.core.paths import get_data_dir

            output_dir = str(get_data_dir() / "reports")
        self.output_dir = output_dir
        os.makedirs(self.output_dir, exist_ok=True)

    def generate_pitch_deck(
        self,
        metrics: dict[str, Any],
        title: str = "Monika Autonomous Trading Agent",
        subtitle: str = "Quantitative Architecture & Performance Deck",
        filename: str | None = None,
    ) -> str:
        """
        Builds and saves a PowerPoint presentation.
        Returns the absolute filepath to the created presentation.
        """
        try:
            import importlib

            Presentation = importlib.import_module("pptx").Presentation
            RGBColor = importlib.import_module("pptx.dml.color").RGBColor
            MSO_SHAPE = importlib.import_module("pptx.enum.shapes").MSO_SHAPE
            util_mod = importlib.import_module("pptx.util")
            Inches, Pt = util_mod.Inches, util_mod.Pt
        except ImportError as e:
            from monika.core.telemetry.reporting.exceptions import MissingDependencyError

            raise MissingDependencyError(
                f"python-pptx is required to generate PPTX presentations ({e}). Install with: pip install python-pptx"
            ) from e

        prs = Presentation()
        # 16:9 Widescreen dimensions
        prs.slide_width = Inches(13.333)
        prs.slide_height = Inches(7.5)

        # Color Palette: Deep Navy & Gold/Phosphor
        NAVY = RGBColor(16, 44, 87)
        GOLD = RGBColor(218, 165, 32)
        DARK_GRAY = RGBColor(40, 44, 52)
        WHITE = RGBColor(255, 255, 255)

        blank_layout = prs.slide_layouts[6]

        # -------------------------------------------------------------
        # Slide 1: Title Slide (Dark Background)
        # -------------------------------------------------------------
        slide1 = prs.slides.add_slide(blank_layout)
        slide_w = prs.slide_width or Inches(13.333)
        slide_h = prs.slide_height or Inches(7.5)
        bg1 = slide1.shapes.add_shape(MSO_SHAPE.RECTANGLE, Inches(0), Inches(0), slide_w, slide_h)
        bg1.fill.solid()
        bg1.fill.fore_color.rgb = NAVY
        bg1.line.color.rgb = NAVY

        tx_box1 = slide1.shapes.add_textbox(Inches(1.0), Inches(2.2), Inches(11.333), Inches(3.0))
        tf1 = tx_box1.text_frame
        tf1.word_wrap = True

        p1 = tf1.paragraphs[0]
        p1.text = title
        p1.font.bold = True
        p1.font.size = Pt(44)
        p1.font.color.rgb = GOLD
        p1.font.name = "Calibri"

        p2 = tf1.add_paragraph()
        p2.text = subtitle
        p2.font.size = Pt(24)
        p2.font.color.rgb = WHITE
        p2.font.name = "Calibri"
        p2.space_before = Pt(12)

        p3 = tf1.add_paragraph()
        now_str = datetime.now(UTC).strftime("%B %Y")
        p3.text = f"MetaTrader 5 Multi-Agent Execution Framework | {now_str}"
        p3.font.size = Pt(14)
        p3.font.italic = True
        p3.font.color.rgb = RGBColor(180, 200, 230)
        p3.space_before = Pt(20)

        # -------------------------------------------------------------
        # Slide 2: Core Philosophy & Architecture
        # -------------------------------------------------------------
        slide2 = prs.slides.add_slide(blank_layout)
        self._add_slide_header(slide2, "Core Philosophy & System Architecture", NAVY, GOLD)

        items_s2 = [
            (
                "AI Proposes, Mechanical Fortress Disposes",
                "Probabilistic LLM models only formulate trade hypotheses. Deterministic Python controls all position sizing, broker execution, and stops.",
            ),
            (
                "Dialectical Multi-Agent Adversarial Debate",
                "Specialized Bullish and Bearish personas cross-examine trade hypotheses. An impartial Investment Judge arbitrates before order creation.",
            ),
            (
                "Fail-Closed Safety Fortress",
                "10-layer immutable RiskGate enforcing daily drawdown ceilings, spread filters, and news event blackout periods.",
            ),
            (
                "MQL5 Dead-Man Switch",
                "Independent Expert Advisor (AIAgent_EA) automatically secures active capital if Python process disconnects.",
            ),
        ]
        self._add_bullet_cards(slide2, items_s2, prs.slide_width, NAVY, DARK_GRAY)

        # -------------------------------------------------------------
        # Slide 3: Performance & Key Metrics
        # -------------------------------------------------------------
        slide3 = prs.slides.add_slide(blank_layout)
        self._add_slide_header(slide3, "Quantitative Performance & Track Record", NAVY, GOLD)

        wins = metrics.get("winning_trades") or 0
        losses = metrics.get("losing_trades") or 0
        kpi_cards = [
            (
                "Total Return",
                _safe_fmt(metrics.get("total_return_pct"), "+.2f", suffix="%", default="0.00%"),
                "Overall portfolio growth",
            ),
            (
                "Annualized Sharpe",
                _safe_fmt(metrics.get("annualized_sharpe"), ".2f", default="0.00"),
                "Risk-adjusted return",
            ),
            (
                "Win Rate",
                _safe_fmt(metrics.get("win_rate_pct"), ".1f", suffix="%", default="0.0%"),
                f"{wins}W / {losses}L",
            ),
            (
                "Profit Factor",
                _safe_fmt(metrics.get("profit_factor"), ".2f", default="0.00"),
                "Gross profit / gross loss",
            ),
            (
                "Max Drawdown",
                _safe_fmt(metrics.get("max_drawdown_pct"), ".2f", suffix="%", default="0.00%"),
                "Peak-to-valley ceiling",
            ),
            (
                "Trade Expectancy",
                _safe_fmt(metrics.get("expectancy_r"), "+.2f", suffix=" R", default="0.00 R"),
                "Average gain per risk unit",
            ),
        ]
        self._add_metric_grid(slide3, kpi_cards, prs.slide_width, NAVY, GOLD)

        # -------------------------------------------------------------
        # Slide 4: Risk Governance Fortress
        # -------------------------------------------------------------
        slide4 = prs.slides.add_slide(blank_layout)
        self._add_slide_header(slide4, "Deterministic Risk Governance (10-Layer RiskGate)", NAVY, GOLD)

        risk_rules = [
            (
                "1. Max Daily Drawdown",
                f"Hard circuit breaker halts intake if daily floating/realized loss hits {DEFAULT_MAX_DAILY_DRAWDOWN_PERCENT:.1f}% limit.",
            ),
            (
                "2. High-Impact News Window",
                "Mandatory ±15 minute blackout around Tier-1 events (FOMC, NFP, CPI, Central Bank rates).",
            ),
            ("3. Volatility Sizing", "Kelly-criterion with dynamic ATR/ADR boundaries for fractional risk protection."),
            ("4. Cross-Asset Correlation", "Prevents concentrated exposure across co-moving FX and commodity pairs."),
        ]
        self._add_bullet_cards(slide4, risk_rules, prs.slide_width, NAVY, DARK_GRAY)

        # -------------------------------------------------------------
        # Slide 5: Disclaimer & Conclusion
        # -------------------------------------------------------------
        slide5 = prs.slides.add_slide(blank_layout)
        self._add_slide_header(slide5, "Operational Governance & Disclaimer", NAVY, GOLD)

        box5 = slide5.shapes.add_textbox(Inches(1.0), Inches(2.0), Inches(11.333), Inches(4.5))
        tf5 = box5.text_frame
        tf5.word_wrap = True

        p_disc = tf5.paragraphs[0]
        p_disc.text = "Strictly for Quantitative Research, Simulation, and Algorithmic Trading Supervision."
        p_disc.font.bold = True
        p_disc.font.size = Pt(20)
        p_disc.font.color.rgb = NAVY

        p_body = tf5.add_paragraph()
        p_body.text = (
            "Monika is an advanced open research platform for MetaTrader 5 multi-agent execution. "
            "All paper-trading models require validated graduation (>50 trades with >=55% win rate) "
            "prior to capital allocation. Past quantitative performance is not indicative of future market returns."
        )
        p_body.font.size = Pt(16)
        p_body.font.color.rgb = DARK_GRAY
        p_body.space_before = Pt(16)

        # Save File (locked to output_dir with flat basename & .pptx extension allowlist)
        if not filename:
            timestamp = datetime.now(UTC).strftime("%Y%m%d_%H%M%S")
            filename = f"monika_pitch_deck_{timestamp}.pptx"
        safe_name = os.path.basename(str(filename).strip())
        if not safe_name or safe_name in (".", "..") or safe_name != str(filename).strip():
            raise ValueError(f"Invalid deck filename (path traversal rejected): {filename!r}")
        if not safe_name.lower().endswith(".pptx"):
            raise ValueError(f"Invalid deck extension (must be .pptx): {safe_name!r}")
        from pathlib import Path
        from monika.core.security.terminal_guard import assert_safe_write_path

        base_dir = Path(self.output_dir).resolve()
        target_path = (base_dir / safe_name).resolve()
        if not target_path.is_relative_to(base_dir):
            raise ValueError(f"Deck path escapes output directory: {target_path}")
        assert_safe_write_path(str(target_path))
        prs.save(str(target_path))
        logger.info(f"Pptx pitch deck successfully saved to {target_path}")
        return str(target_path)

    def _add_slide_header(self, slide, title_text, navy_color, gold_color):
        import importlib

        util_mod = importlib.import_module("pptx.util")
        Inches, Pt = util_mod.Inches, util_mod.Pt

        header_box = slide.shapes.add_textbox(Inches(1.0), Inches(0.6), Inches(11.333), Inches(1.0))
        tf = header_box.text_frame
        p = tf.paragraphs[0]
        p.text = title_text
        p.font.bold = True
        p.font.size = Pt(28)
        p.font.color.rgb = navy_color
        p.font.name = "Calibri"

    def _add_bullet_cards(self, slide, items, slide_width, navy_color, dark_gray):
        import importlib

        RGBColor = importlib.import_module("pptx.dml.color").RGBColor
        MSO_SHAPE = importlib.import_module("pptx.enum.shapes").MSO_SHAPE
        util_mod = importlib.import_module("pptx.util")
        Inches, Pt = util_mod.Inches, util_mod.Pt

        card_width = Inches(5.4)
        card_height = Inches(2.2)
        top_row_y = Inches(1.8)
        bot_row_y = Inches(4.3)
        left_col_x = Inches(1.0)
        right_col_x = Inches(6.9)

        coords = [
            (left_col_x, top_row_y),
            (right_col_x, top_row_y),
            (left_col_x, bot_row_y),
            (right_col_x, bot_row_y),
        ]

        for idx, (title, desc) in enumerate(items[:4]):
            x, y = coords[idx]
            shape = slide.shapes.add_shape(MSO_SHAPE.ROUNDED_RECTANGLE, x, y, card_width, card_height)
            shape.fill.solid()
            shape.fill.fore_color.rgb = RGBColor(245, 248, 252)
            shape.line.color.rgb = RGBColor(210, 225, 245)

            tx_box = slide.shapes.add_textbox(
                x + Inches(0.2), y + Inches(0.2), card_width - Inches(0.4), card_height - Inches(0.4)
            )
            tf = tx_box.text_frame
            tf.word_wrap = True

            p_title = tf.paragraphs[0]
            p_title.text = title
            p_title.font.bold = True
            p_title.font.size = Pt(16)
            p_title.font.color.rgb = navy_color

            p_desc = tf.add_paragraph()
            p_desc.text = desc
            p_desc.font.size = Pt(13)
            p_desc.font.color.rgb = dark_gray
            p_desc.space_before = Pt(8)

    def _add_metric_grid(self, slide, metrics, slide_width, navy_color, gold_color):
        import importlib

        RGBColor = importlib.import_module("pptx.dml.color").RGBColor
        MSO_SHAPE = importlib.import_module("pptx.enum.shapes").MSO_SHAPE
        util_mod = importlib.import_module("pptx.util")
        Inches, Pt = util_mod.Inches, util_mod.Pt

        card_width = Inches(3.5)
        card_height = Inches(2.2)
        coords = [
            (Inches(1.0), Inches(1.8)),
            (Inches(4.9), Inches(1.8)),
            (Inches(8.8), Inches(1.8)),
            (Inches(1.0), Inches(4.3)),
            (Inches(4.9), Inches(4.3)),
            (Inches(8.8), Inches(4.3)),
        ]

        for idx, (title, value, subtext) in enumerate(metrics[:6]):
            x, y = coords[idx]
            shape = slide.shapes.add_shape(MSO_SHAPE.ROUNDED_RECTANGLE, x, y, card_width, card_height)
            shape.fill.solid()
            shape.fill.fore_color.rgb = RGBColor(245, 248, 252)
            shape.line.color.rgb = RGBColor(210, 225, 245)

            tx = slide.shapes.add_textbox(
                x + Inches(0.2), y + Inches(0.15), card_width - Inches(0.4), card_height - Inches(0.3)
            )
            tf = tx.text_frame
            tf.word_wrap = True

            p_title = tf.paragraphs[0]
            p_title.text = title.upper()
            p_title.font.bold = True
            p_title.font.size = Pt(12)
            p_title.font.color.rgb = RGBColor(120, 130, 145)

            p_val = tf.add_paragraph()
            p_val.text = value
            p_val.font.bold = True
            p_val.font.size = Pt(28)
            p_val.font.color.rgb = navy_color
            p_val.space_before = Pt(4)

            p_sub = tf.add_paragraph()
            p_sub.text = subtext
            p_sub.font.size = Pt(11)
            p_sub.font.color.rgb = RGBColor(140, 150, 165)
            p_sub.space_before = Pt(4)
