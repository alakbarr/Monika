"""
Textual TUI & Chat CSS Builders for Monika Swiss Precision Theme Engine.
"""

from __future__ import annotations

from typing import TYPE_CHECKING, Optional

if TYPE_CHECKING:
    from monika.interfaces.cli.theme import ThemePack


def build_tui_css(theme: Optional[ThemePack] = None) -> str:
    """Generate theme-aware CSS for Textual TUI dashboard (Monika Swiss Precision)."""
    from monika.interfaces.cli.theme import get_theme

    t = theme or get_theme()
    return f"""
Screen {{
    background: {t.background};
    color: {t.text};
}}

Header {{
    background: {t.surface_raised};
    color: {t.text};
    text-style: bold;
}}

#ticker {{
    height: 3;
    background: {t.surface_raised};
    color: {t.primary};
    padding: 0 1;
    border-bottom: solid {t.border};
}}

#main_tabs {{
    height: 1fr;
}}

TabbedContent {{
    background: {t.background};
    color: {t.text};
}}

Tabs {{
    background: {t.surface};
    color: {t.text};
    border-bottom: solid {t.border};
}}

Tab {{
    padding: 0 2;
    color: {t.muted};
}}

Tab:hover {{
    color: {t.text};
    background: {t.surface_raised};
}}

Tabs > Tab.-active,
Tab.-active {{
    color: {t.background} !important;
    background: {t.accent} !important;
    text-style: bold;
}}

#tab_overview, #tab_analysis, #tab_signals, #tab_risk, #tab_performance, #tab_market, #tab_plugins, #tab_benchmark, #tab_chat {{
    height: 1fr;
    padding: 0;
}}

#main_panels {{
    height: 1fr;
    margin: 0;
    padding: 0;
}}

#main_panels.stacked-panels {{
    layout: vertical;
}}

#main_panels.stacked-panels #positions_container {{
    width: 100%;
    height: 50%;
}}

#main_panels.stacked-panels #activity_container {{
    width: 100%;
    height: 50%;
}}

#positions_container {{
    width: 55%;
    height: 100%;
    border: solid {t.border};
    background: {t.surface};
    padding: 0;
}}

#activity_container {{
    width: 45%;
    height: 100%;
    border: solid {t.border};
    background: {t.surface};
    padding: 0;
}}

.panel_title {{
    background: {t.surface_raised};
    color: {t.primary};
    text-style: bold;
    padding: 0 1;
    height: 2;
    border-bottom: solid {t.border};
}}

#positions_table {{
    height: 1fr;
    background: {t.background};
}}

DataTable {{
    background: {t.background};
    color: {t.text};
}}

DataTable > .datatable--header {{
    background: {t.surface_raised};
    color: {t.muted};
    text-style: bold;
}}

DataTable > .datatable--cursor {{
    background: {t.surface_overlay};
    color: {t.accent};
    text-style: bold;
}}

RichLog {{
    background: {t.background};
    color: {t.text};
}}

Toast {{
    background: {t.surface_overlay};
    color: {t.text};
    border: solid {t.border_strong};
}}

.toast--title {{
    text-style: bold;
    color: {t.primary};
}}

Toast.-information {{
    border-left: outer {t.accent};
}}

Toast.-warning {{
    border-left: outer {t.stamp_warn_color};
}}

Toast.-error {{
    border-left: outer {t.stamp_err_color};
}}

#activity_log {{
    height: 1fr;
    background: {t.background};
    color: {t.text};
}}

#analysis_horizontal, #perf_horizontal, #market_horizontal, #benchmark_horizontal {{
    height: 1fr;
    margin: 0;
    padding: 0;
}}

#signals_container, #risk_container, #plugins_container, #benchmark_left_container, #benchmark_right_container {{
    width: 100%;
    height: 100%;
    border: solid {t.border};
    background: {t.surface};
    padding: 0;
}}

#benchmark_left_container {{
    width: 55%;
}}

#benchmark_right_container {{
    width: 45%;
}}

#market_macro_container {{
    width: 55%;
    height: 100%;
    border: solid {t.border};
    background: {t.surface};
    padding: 0;
}}

#market_rates_container {{
    width: 45%;
    height: 100%;
    border: solid {t.border};
    background: {t.surface};
    padding: 0;
}}

#signals_table, #risk_table, #market_table, #market_rates_table, #plugins_table, #perf_table, #benchmark_leaderboard_table, #benchmark_experiments_table {{
    height: 1fr;
    background: {t.background};
}}

#analysis_container {{
    width: 50%;
    height: 100%;
    border: solid {t.border};
    background: {t.surface};
    padding: 0;
}}

#cycle_tree {{
    height: 1fr;
    background: {t.background};
    color: {t.text};
    padding: 1;
}}

#analysis_log_container {{
    width: 50%;
    height: 100%;
    border: solid {t.border};
    background: {t.surface};
    padding: 0;
}}

#analysis_detail_log {{
    height: 1fr;
    background: {t.background};
    color: {t.text};
}}

#perf_left_container {{
    width: 45%;
    height: 100%;
    border: solid {t.border};
    background: {t.surface};
    padding: 0;
}}

#perf_right_container {{
    width: 55%;
    height: 100%;
    border: solid {t.border};
    background: {t.surface};
    padding: 0;
}}

#perf_sparkline {{
    padding: 1;
    color: {t.accent};
    background: {t.background};
    height: auto;
}}

#performance_container {{
    height: 1fr;
    padding: 0;
    background: {t.background};
}}

#cmd_input {{
    dock: bottom;
    height: 3;
    background: {t.surface_raised};
    color: {t.text};
    border-top: solid {t.border};
    border: solid {t.border_strong};
}}

#cmd_input:focus {{
    border: heavy {t.accent};
}}

#status_bar {{
    dock: bottom;
    height: 1;
    border: none;
    background: {t.surface};
    color: {t.text};
    padding: 0 1;
}}

Footer {{
    background: {t.surface_raised};
    color: {t.text};
    border-top: solid {t.border};
}}

Footer > .footer--key,
FooterKey > .footer-key--key {{
    background: {t.surface_overlay};
    color: {t.primary};
    text-style: bold;
}}

Footer > .footer--description,
FooterKey > .footer-key--description {{
    color: {t.text};
}}

KillConfirmModalScreen, ApprovalModalScreen, PluginInstallModalScreen {{
    align: center middle;
    background: rgba(0, 0, 0, 0.75);
}}

#kill_dialog, #approval_dialog, #plugin_install_dialog {{
    width: 68;
    height: auto;
    background: {t.surface_overlay};
    border: heavy {t.stamp_err_color};
    padding: 1 2;
}}

#approval_dialog {{
    border: heavy {t.accent};
}}

#plugin_install_dialog {{
    width: 72;
    border: heavy {t.stamp_warn_color};
}}

#kill_title, #approval_title, #plugin_title {{
    text-align: center;
    width: 100%;
    color: {t.stamp_err_color};
    text-style: bold;
    padding-bottom: 1;
    border-bottom: solid {t.border};
}}

#approval_title {{
    color: {t.accent};
}}

#plugin_title {{
    color: {t.stamp_warn_color};
}}

#kill_msg, #approval_desc {{
    text-align: center;
    color: {t.text};
    padding: 1 0;
}}

#kill_buttons, #approval_buttons, #plugin_buttons {{
    align: center middle;
    height: auto;
    margin-top: 1;
}}

#kill_buttons Button, #approval_buttons Button, #plugin_buttons Button {{
    margin: 0 1;
}}
"""


def build_chat_css(theme: Optional[ThemePack] = None) -> str:
    """Generate theme-aware CSS for Textual chat screen."""
    from monika.interfaces.cli.theme import get_theme

    t = theme or get_theme()
    return f"""
ChatScreen {{
    background: {t.background};
    color: {t.text};
}}

#chat_header {{
    height: 2;
    background: {t.surface_raised};
    color: {t.primary};
    padding: 0 1;
    border-bottom: solid {t.border};
}}

#transcript {{
    height: 1fr;
    background: {t.background};
    color: {t.text};
    padding: 1 2;
}}

#streaming_output {{
    height: auto;
    max-height: 4;
    background: {t.background};
    color: {t.accent};
    padding: 0 2;
}}

#chat_input {{
    dock: bottom;
    background: {t.surface_raised};
    color: {t.text};
    border: solid {t.border_strong};
    height: 3;
}}

#chat_input:focus {{
    border: heavy {t.accent};
}}
"""
