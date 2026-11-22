# ==============================================================================
# File: src/monika/interfaces/cli/tui_app/widgets.py
# Description: Custom Textual UI widgets for Monika TUI Terminal Dashboard
# ==============================================================================

from __future__ import annotations

from typing import Dict, List, Optional

from textual.app import ComposeResult
from textual.binding import Binding
from textual.containers import Container, Horizontal
from textual.screen import ModalScreen
from textual.widgets import Button, Label, Static

from monika.interfaces.cli.formatters import (
    fmt_pct,
    fmt_price,
    fmt_usd,
    glyph,
    rich_escape_brackets,
)
from monika.interfaces.cli.sparklines import bar_gauge, braille_sparkline
from monika.interfaces.cli.theme import ThemePack, get_theme


def _resolve_widget_theme(widget: Static) -> ThemePack:
    """Resolve active ThemePack from parent Textual app, falling back to default theme."""
    try:
        app = widget.app
        pack = getattr(app, "theme_pack", None)
        if isinstance(pack, ThemePack):
            return pack
    except Exception:
        import logging as _logging

        _logging.getLogger("monika.suppressed").debug("suppressed")
    return get_theme()


def _resolve_terminal_width(widget: Static) -> int:
    """Resolve current terminal width from parent Textual app, falling back to 100 cols."""
    try:
        app = widget.app
        return int(getattr(app, "terminal_width", 100) or 100)
    except Exception:
        return 100


class LiveTickerBanner(Static):
    """Top live ticker / system status banner with braille sparklines and trend arrows."""

    def __init__(self, *args, **kwargs) -> None:
        super().__init__(*args, **kwargs)
        self._prev_quotes: Dict[str, float] = {}

    def update_status(
        self,
        real_count: int,
        paper_count: int,
        daily_pnl: float,
        pnl_pct: Optional[float],
        vix: Optional[float],
        kill_switch: bool,
        system_paused: bool,
        auto_execute: bool,
        quotes: Optional[Dict[str, float]] = None,
        pnl_history: Optional[List[float]] = None,
        vix_history: Optional[List[float]] = None,
        equity: Optional[float] = None,
    ) -> None:
        t = _resolve_widget_theme(self)
        quotes = quotes or {}
        quote_strs = []
        up_glyph = glyph("trend_up")
        down_glyph = glyph("trend_down")
        flat_glyph = glyph("trend_flat")

        for sym, price in quotes.items():
            prev = self._prev_quotes.get(sym)
            if prev is None or price == prev:
                trend = f"[dim {t.muted}]{flat_glyph}[/]"
            elif price > prev:
                trend = f"[bold {t.profit}]{up_glyph}[/]"
            else:
                trend = f"[bold {t.loss}]{down_glyph}[/]"
            price_str = fmt_price(price, sym)
            quote_strs.append(f"[bold {t.text}]{sym}[/] {trend} [{t.primary}]{price_str}[/]")
        self._prev_quotes = dict(quotes)
        term_w = _resolve_terminal_width(self)
        compact = term_w < 95
        sep = " │ " if compact else "  │  "

        if not quote_strs:
            quotes_part = f"[dim {t.muted}]MARKET FEED: AWAITING ACTIVE TICK DATA...[/]"
        else:
            quotes_part = sep.join(quote_strs)

        pnl_color = t.profit if daily_pnl >= 0 else t.loss
        pnl_formatted = fmt_usd(daily_pnl, signed=True)
        pct_str = f" ({fmt_pct(pnl_pct, signed=True)})" if pnl_pct is not None else ""
        pnl_spark = (
            f"  [{pnl_color}]{braille_sparkline(pnl_history, width=10)}[/]" if (pnl_history and not compact) else ""
        )
        pnl_str = f"[bold {pnl_color}]{pnl_formatted}{pct_str}[/]{pnl_spark}"

        ks_str = (
            f"[bold {t.loss}]{glyph('status_halted')} \\[HALTED][/]"
            if kill_switch
            else f"[bold {t.profit}]{glyph('status_nominal')} \\[NOMINAL][/]"
        )
        state_str = (
            f"[bold {t.warn}]{glyph('status_paused')} \\[PAUSED][/]"
            if system_paused
            else f"[bold {t.profit}]{glyph('status_nominal')} \\[ACTIVE][/]"
        )
        exec_str = (
            f"[bold {t.loss}]{glyph('mode_live')} \\[LIVE][/]"
            if (auto_execute and real_count > 0 and paper_count == 0)
            else (
                f"[bold {t.warn}]{glyph('mode_paper')} \\[PAPER·AUTO][/]"
                if auto_execute
                else f"[dim {t.muted}]{glyph('mode_paper')} \\[MANUAL][/]"
            )
        )

        eq_str = fmt_usd(equity) if equity is not None else ""
        eq_part = f"Equity: [{t.text}]{eq_str}[/]{sep}" if eq_str else ""

        # UX-031: Primary line 1 renders L0 safety telemetry first so it is never clipped on 80x24/100x30/120x40
        if compact:
            line1 = f"Mode: {exec_str}{sep}{eq_part}PnL: {pnl_str}{sep}Gate: {ks_str}{sep}{quotes_part}"
            line2 = f"Pos: [bold {t.text}]{real_count}R/{paper_count}P[/]{sep}Sys: {state_str}"
        else:
            line1 = (
                f"Mode: {exec_str}  │  {eq_part}Daily PnL: {pnl_str}  │  Kill Gate: {ks_str}  │  Quotes: {quotes_part}"
            )
            vix_part = ""
            if vix is not None:
                vix_spark = f" [{t.accent}]{braille_sparkline(vix_history, width=8)}[/]" if vix_history else ""
                vix_part = f"  │  [bold {t.text}]VIX[/] [{t.warn}]{vix:.2f}[/]{vix_spark}"
            line2 = f"Positions: [bold {t.text}]{real_count}R/{paper_count}P[/]  │  System: {state_str}{vix_part}"

        self.update(f"{line1}\n{line2}")


class StatusBar(Static):
    """Interactive status footer showing tokens, cache hit rate, context gauge, cost, uptime, and busy status."""

    def update_metrics(
        self,
        cached_tokens: int,
        input_tokens: int,
        output_tokens: int,
        cost_usd: float,
        uptime_seconds: int,
        ws_status: str,
        context_used: int = 0,
        context_max: int = 200000,
        cache_hit_rate: float = 0.0,
        busy_status: str = "",
        budget_tier: str = "T1 (100%)",
        terminal_width: int = 100,
    ) -> None:
        t = _resolve_widget_theme(self)
        hours, rem = divmod(uptime_seconds, 3600)
        minutes, seconds = divmod(rem, 60)
        uptime_str = f"{hours}h {minutes}m {seconds}s" if hours else f"{minutes}m {seconds}s"

        tok_str = f"↑{input_tokens / 1000:.1f}k ↓{output_tokens / 1000:.1f}k"

        # Context window gauge
        gauge_bar, _ = bar_gauge(context_used, context_max, width=8 if terminal_width < 110 else 10)
        pct = (context_used / context_max * 100) if context_max > 0 else 0.0
        gauge_color = t.profit if pct < 50 else (t.warn if pct < 80 else t.loss)
        ctx_str = f"[{gauge_color}]{gauge_bar}[/] [{t.text}]{pct:.0f}%[/]"

        # Cache hit rate
        cache_str = f"[{t.accent}]◎ {cache_hit_rate:.1f}%[/]"

        # Budget Tier
        tier_color = t.profit if "T1" in budget_tier else (t.warn if "T2" in budget_tier else t.loss)
        budget_str = f"  │  [dim {t.muted}]Budget:[/] [{tier_color}]{rich_escape_brackets(budget_tier)}[/]"

        # Busy input indicator
        busy_str = f"  │  [{t.accent}]{rich_escape_brackets(busy_status)}[/]" if busy_status else ""
        safe_ws = rich_escape_brackets(ws_status)

        # Width-budget aware formatting: compact when terminal is constrained (< 90 cols)
        if terminal_width < 90:
            content = (
                f"[dim {t.muted}]Tok:[/] [{t.text}]{tok_str}[/] │ "
                f"[dim {t.muted}]Hit:[/] {cache_str} │ "
                f"[dim {t.muted}]Cost:[/] [{t.accent}]${cost_usd:.3f}[/] │ "
                f"[dim {t.muted}]Feed:[/] {safe_ws}{busy_str}"
            )
        else:
            content = (
                f"[dim {t.muted}]Tokens:[/] [{t.text}]{tok_str}[/]  │  "
                f"[dim {t.muted}]Cache:[/] {cache_str}  │  "
                f"[dim {t.muted}]Context:[/] {ctx_str}  │  "
                f"[dim {t.muted}]Cost:[/] [{t.accent}]${cost_usd:.4f}[/]  │  "
                f"[dim {t.muted}]Uptime:[/] [{t.text}]{uptime_str}[/]"
                f"{budget_str}  │  "
                f"[dim {t.muted}]Feed:[/] {safe_ws}{busy_str}"
            )
        self.update(content)


class KillConfirmModalScreen(ModalScreen[bool]):
    """Modal screen prompting operator to confirm emergency kill switch."""

    DEFAULT_CSS = """
    KillConfirmModalScreen {
        align: center middle;
        background: rgba(10, 12, 16, 0.78);
    }
    #kill_dialog {
        width: 66;
        height: auto;
        padding: 1 2;
    }
    #kill_title {
        text-align: center;
        width: 100%;
        text-style: bold;
        padding-bottom: 1;
    }
    #kill_msg {
        text-align: center;
        padding: 1 0;
    }
    #kill_buttons {
        align: center middle;
        height: auto;
        margin-top: 1;
    }
    #kill_buttons Button {
        margin: 0 1;
    }
    """
    BINDINGS = [
        Binding("escape", "cancel", "Cancel", show=True),
        Binding("y", "confirm", "Yes", show=False),
        Binding("n", "cancel", "No", show=False),
    ]

    def compose(self) -> ComposeResult:
        with Container(id="kill_dialog"):
            yield Label(r"■ \[EMERGENCY] KILL SWITCH CONFIRMATION", id="kill_title")
            yield Label(
                "Are you sure you want to trigger the EMERGENCY KILL SWITCH?\n"
                "This will close all open positions and halt autonomous trading.",
                id="kill_msg",
            )
            with Horizontal(id="kill_buttons"):
                yield Button(r"CONFIRM HALT \[Y]", variant="error", id="btn_confirm")
                yield Button(r"CANCEL \[Esc/N]", variant="default", id="btn_cancel")

    def on_mount(self) -> None:
        try:
            self.query_one("#btn_confirm", Button).focus()
        except Exception:
            import logging as _logging

            _logging.getLogger("monika.suppressed").debug("suppressed")

    def on_button_pressed(self, event: Button.Pressed) -> None:
        if event.button.id == "btn_confirm":
            self.dismiss(True)
        else:
            self.dismiss(False)

    def action_confirm(self) -> None:
        self.dismiss(True)

    def action_cancel(self) -> None:
        self.dismiss(False)
