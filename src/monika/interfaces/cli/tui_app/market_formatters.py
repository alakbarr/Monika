# ==============================================================================
# File: interfaces/cli/tui_app/market_formatters.py
# Description: Pure row formatting helpers for TUI macro rates and calendar tables
# ==============================================================================

from typing import Any

from rich.text import Text


def build_market_rates_rows(
    data: dict[str, Any], yields_info: dict[str, Any], fg_info: dict[str, Any], theme: Any
) -> list[tuple[Any, ...]]:
    """Build display rows for the TUI market rates and sentiment table."""
    spread = yields_info.get("spread_2s10s")
    is_inv = yields_info.get("is_inverted")
    spread_txt = f"{spread:+.2f}%" if spread is not None else "N/A"
    if is_inv is True:
        curve_bias = f"[bold {theme.loss}]INVERTED (RECESSION)[/]"
    elif is_inv is False and spread is not None:
        curve_bias = f"[bold {theme.profit}]NORMAL CURVE[/]"
    else:
        curve_bias = "[dim]UNAVAILABLE[/]"

    fg_raw = fg_info.get("current_value")
    fg_cls = str(fg_info.get("classification") or "UNAVAILABLE").upper()
    fg_txt = f"{int(fg_raw)} / 100" if isinstance(fg_raw, (int, float)) else "N/A"
    if not isinstance(fg_raw, (int, float)):
        fg_style = "[dim]UNAVAILABLE[/]"
    elif int(fg_raw) <= 30:
        fg_style = f"[bold {theme.loss}]{fg_cls}[/]"
    elif int(fg_raw) >= 70:
        fg_style = f"[bold {theme.profit}]{fg_cls}[/]"
    else:
        fg_style = f"[dim]{fg_cls}[/]"

    fomc_rate = yields_info.get("fed_funds_rate") or data.get("fed_funds_rate")
    fomc_txt = str(fomc_rate) if fomc_rate else "N/A"
    fomc_bias = "[dim]POLICY BENCHMARK[/]" if fomc_rate else "[dim]UNAVAILABLE[/]"

    rows: list[tuple[Any, ...]] = [
        ("FOMC Target Rate", fomc_txt, "Policy Stance", fomc_bias),
        ("US 2s10s Spread", spread_txt, "Recession Gauge", curve_bias),
        ("Fear & Greed Index", fg_txt, "Market Sentiment", fg_style),
    ]
    for y in yields_info.get("treasury_yields", [])[:3]:
        rows.append(
            (
                f"US Treasury {y.get('tenor')}",
                Text(f"{float(y.get('yield_percent', 0.0)):.2f}%", justify="right"),
                "Yield Benchmark",
                "[dim]BENCHMARK[/]",
            )
        )
    return rows


def build_calendar_rows(cal_events: list[dict[str, Any]], theme: Any) -> list[tuple[Any, ...]]:
    """Build display rows for the TUI macro calendar table."""
    rows: list[tuple[Any, ...]] = []
    for ev in cal_events:
        raw_time = str(ev.get("event_time", ""))
        time_display = (
            (raw_time.split("T")[1][:5] + " UTC") if "T" in raw_time else (raw_time[:10] if raw_time else "—")
        )
        imp = str(ev.get("impact", "LOW")).upper()
        if imp in ("HIGH", "RED"):
            imp_styled = f"[bold {theme.loss}]HIGH[/]"
        elif imp in ("MED", "MEDIUM", "ORANGE"):
            imp_styled = f"[bold {theme.warning}]MED[/]"
        else:
            imp_styled = "[dim]LOW[/]"
        rows.append(
            (
                time_display,
                str(ev.get("currency", "USD")).upper(),
                str(ev.get("event_name", "Macro Event")),
                imp_styled,
                str(ev.get("forecast") or "—"),
                str(ev.get("actual") or "—"),
            )
        )
    return rows
