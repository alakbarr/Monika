# ==============================================================================
# File: src/monika/interfaces/cli/overlays/approval_modal.py
# Description: Textual Modal Screen for Operator Action & Trade Approval (HITL)
# ==============================================================================

"""Interactive Modal Dialog for Human-in-the-Loop (HITL) trade action approvals.

Features:
- Full risk preview (Symbol, Action, Direction, Lots, Entry, SL, TP, Risk/Reward)
- 3-tier approval choices: Allow Once, Allow Session (4h), Deny
- Keyboard shortcuts: [1] Allow Once, [2] Allow Session, [3 / Esc] Deny
- Monika Swiss Precision token-driven styling (theme-adaptive)
"""

from __future__ import annotations

import logging
from typing import Any, Dict, Optional

from textual.app import ComposeResult
from textual.binding import Binding
from textual.containers import Container, Horizontal, Vertical
from textual.screen import ModalScreen
from textual.widgets import Button, Label, Static

from monika.interfaces.cli.formatters import (
    fmt_lots,
    fmt_price,
    fmt_usd,
    rich_escape_brackets,
)
from monika.interfaces.cli.theme import ThemePack, get_theme

logger = logging.getLogger("TradingAgent.TUI")


class ApprovalModalScreen(ModalScreen[Optional[str]]):
    """Modal screen prompting the operator to review and approve/deny a proposed agent action.

    Returns: 'allow_once' | 'allow_session' | 'deny' | None
    """

    DEFAULT_CSS = """
    ApprovalModalScreen {
        align: center middle;
        background: rgba(10, 12, 16, 0.78);
    }

    #approval_dialog {
        width: 78;
        height: auto;
        max-height: 85%;
        padding: 1 2;
    }

    #approval_title {
        text-align: center;
        width: 100%;
        text-style: bold;
        padding-bottom: 1;
    }

    #approval_desc {
        padding: 1 0;
    }

    .detail_row {
        height: auto;
        padding: 0 1;
    }

    .detail_label {
        width: 22;
        text-style: bold;
    }

    .detail_value {
        width: 1fr;
    }

    #approval_warning {
        margin: 1 0;
        padding: 1;
        text-align: center;
        text-style: bold;
    }

    #button_bar {
        align: center middle;
        height: auto;
        margin-top: 1;
        padding-top: 1;
    }

    #button_bar Button {
        margin: 0 1;
        min-width: 18;
    }

    #shortcut_hint {
        text-align: center;
        margin-top: 1;
    }
    """

    BINDINGS = [
        Binding("1", "allow_once", "Allow Once", show=True),
        Binding("2", "allow_session", "Allow Session (4h)", show=True),
        Binding("3", "deny", "Deny", show=True),
        Binding("escape", "deny", "Deny / Close", show=True),
        Binding("a", "allow_once", "Allow Once", show=False),
        Binding("s", "allow_session", "Allow Session", show=False),
        Binding("d", "deny", "Deny", show=False),
    ]

    def __init__(self, action: Dict[str, Any], *args: Any, **kwargs: Any) -> None:
        super().__init__(*args, **kwargs)
        self.action = action
        self.action_id = str(action.get("action_id") or action.get("id") or "")
        self.action_type = str(action.get("action_type") or "trade_action")
        self.description = action.get("description", "Proposed trade execution action")
        self.params = action.get("params") or action.get("parameters") or {}
        if not isinstance(self.params, dict):
            self.params = {}
        self._expires_at_ts = self._parse_expires_at(action.get("expires_at"))
        self._ttl_timer: Any = None

    @staticmethod
    def _parse_expires_at(raw: Any) -> Optional[float]:
        if raw is None:
            return None
        if isinstance(raw, (int, float)):
            return float(raw)
        if isinstance(raw, str) and raw.strip():
            try:
                from datetime import datetime

                return datetime.fromisoformat(raw.strip().replace("Z", "+00:00")).timestamp()
            except ValueError:
                return None
        return None

    def on_mount(self) -> None:
        # Fail-closed default focus: focus Deny so accidental Enter never approves capital risk
        try:
            self.query_one("#btn_deny", Button).focus()
        except Exception as exc:
            logger.debug("Approval modal default deny button focus skipped: %s", exc)
        if self._expires_at_ts is not None:
            self._ttl_timer = self.set_interval(1.0, self._tick_ttl)

    def _tick_ttl(self) -> None:
        import time

        if self._expires_at_ts is None:
            return
        remaining = int(self._expires_at_ts - time.time())
        if remaining <= 0:
            if self._ttl_timer is not None:
                self._ttl_timer.stop()
            self.dismiss("deny")
            return
        try:
            warn = self.query_one("#approval_warning", Static)
            t = self._active_theme()
            warn.update(f"[bold {t.warn}]\\[WARNING] Expires in {remaining}s. Auto-deny on timeout.[/]")
        except Exception as exc:
            logger.debug("Approval modal expiry banner refresh skipped: %s", exc)

    def _active_theme(self) -> ThemePack:
        try:
            pack = getattr(self.app, "theme_pack", None)
            if isinstance(pack, ThemePack):
                return pack
        except Exception as exc:
            logger.debug("Approval modal theme lookup fell back to default: %s", exc)
        return get_theme()

    def compose(self) -> ComposeResult:
        t = self._active_theme()
        sym_str = str(self.params.get("symbol") or self.action.get("symbol") or "")

        with Container(id="approval_dialog"):
            yield Label(r"◆ \[HITL] OPERATOR ACTION APPROVAL REQUIRED", id="approval_title")

            yield Static(f"[bold {t.text}]{rich_escape_brackets(self.description)}[/]", id="approval_desc")

            symbol = self.params.get("symbol") or self.action.get("symbol")
            direction = self.params.get("direction") or self.action.get("direction")
            volume = self.params.get("volume") or self.params.get("lots") or self.action.get("volume")
            entry = self.params.get("entry_price") or self.params.get("entry") or self.action.get("entry_price")
            sl = self.params.get("sl") or self.params.get("stop_loss") or self.action.get("sl")
            tp = self.params.get("tp") or self.params.get("take_profit") or self.action.get("tp")
            risk_usd = self.params.get("risk_usd") or self.action.get("risk_usd")

            if symbol or direction or volume or entry:
                with Vertical(id="details_container"):
                    if symbol:
                        with Horizontal(classes="detail_row"):
                            yield Label("INSTRUMENT / SYMBOL:", classes="detail_label")
                            yield Label(f"[bold {t.accent}]{symbol}[/]", classes="detail_value")
                    if direction:
                        is_buy = str(direction).lower() == "buy"
                        dir_color = t.profit if is_buy else t.loss
                        dir_glyph = "▲" if is_buy else "▼"
                        with Horizontal(classes="detail_row"):
                            yield Label("ORDER DIRECTION:", classes="detail_label")
                            yield Label(
                                f"[bold {dir_color}]{dir_glyph} {str(direction).upper()}[/]",
                                classes="detail_value",
                            )
                    if volume is not None:
                        with Horizontal(classes="detail_row"):
                            yield Label("POSITION VOLUME:", classes="detail_label")
                            yield Label(f"{fmt_lots(volume)} Lots", classes="detail_value")
                    if entry is not None:
                        with Horizontal(classes="detail_row"):
                            yield Label("PROPOSED ENTRY:", classes="detail_label")
                            yield Label(f"{fmt_price(entry, sym_str)}", classes="detail_value")
                    if sl is not None:
                        with Horizontal(classes="detail_row"):
                            yield Label("STOP LOSS (SL):", classes="detail_label")
                            yield Label(f"[{t.loss}]{fmt_price(sl, sym_str)}[/]", classes="detail_value")
                    if tp is not None:
                        with Horizontal(classes="detail_row"):
                            yield Label("TAKE PROFIT (TP):", classes="detail_label")
                            yield Label(f"[{t.profit}]{fmt_price(tp, sym_str)}[/]", classes="detail_value")
                    if risk_usd is not None:
                        try:
                            clean_risk = float(str(risk_usd).replace("$", "").replace(",", "").strip())
                            risk_str = fmt_usd(clean_risk)
                        except ValueError, TypeError:
                            risk_str = str(risk_usd)
                        with Horizontal(classes="detail_row"):
                            yield Label("PROJECTED RISK:", classes="detail_label")
                            yield Label(f"[bold {t.warn}]{risk_str}[/]", classes="detail_value")

            yield Static(
                f"[bold {t.warn}]\\[WARNING] Capital at risk. Verifying MT5 margin and RiskGate invariants before placement.[/]",
                id="approval_warning",
            )

            with Horizontal(id="button_bar"):
                yield Button(r"\[1] Allow Once", id="btn_allow_once", variant="success")
                yield Button(r"\[2] Allow Session (4h)", id="btn_allow_session", variant="primary")
                yield Button(r"\[3 / Esc] Deny", id="btn_deny", variant="error")

            yield Label(
                r"Shortcuts: \[1/a] Allow Once • \[2/s] Allow 4h • \[3/d/Esc] Deny",
                id="shortcut_hint",
            )

    def on_button_pressed(self, event: Button.Pressed) -> None:
        button_id = event.button.id
        if button_id == "btn_allow_once":
            self.action_allow_once()
        elif button_id == "btn_allow_session":
            self.action_allow_session()
        elif button_id == "btn_deny":
            self.action_deny()

    def action_allow_once(self) -> None:
        self.dismiss("allow_once")

    def action_allow_session(self) -> None:
        self.dismiss("allow_session")

    def action_deny(self) -> None:
        self.dismiss("deny")
