# ==============================================================================
# File: analysis/stage2_prefetcher.py
# ==============================================================================

"""
Stage 2 Data Bundler (Prefetcher).

Fungsi: Menarik data teknikal dasar (SMC, OHLCV, dll.) sebelum AI Stage 2 berjalan.
Tujuan: Menghemat token & waktu dengan mengubah belasan panggilan tool menjadi satu teks ringkasan (bundle).
"""

import asyncio
import base64
import json
import logging
from datetime import datetime, timezone
from pathlib import Path
from typing import Any, Dict, List, Optional, Tuple, Union

import monika.core.primitives.clock as clock
from monika.application.analysis.calculators.confluence_calculator import (
    calculate_confluence,
    calculate_priced_in_subscores,
)
from monika.application.analysis.tools.tool_executor import ToolExecutor
from monika.domain.ports.analysis_repository import get_analysis_data_port
from monika.domain.ports.memory_store_port import get_memory_store_port
from monika.domain.ports.runtime_ports import (
    get_prompt_compressor_factory,
    get_timesfm_engine,
    get_write_session_scope,
    resolve_task_client_or_fallback,
)

logger = logging.getLogger("TradingAgent.Stage2Prefetcher")

# Tool yang akan di pre-fetch
# Ini mencakup alur Tahap 2 standar yang biasanya dipanggil manual oleh model
STANDARD_FETCH_TASKS = [
    ("get_fundamental_brief", {}),
    ("get_market_session", {}),
    ("get_dxy", {"days_back": 5}),
    ("get_vix", {"days_back": 5}),
    ("get_open_positions", {}),
    ("get_risk_state", {}),
    ("get_economic_calendar", {"impact_filter": "high_and_medium", "hours_ahead": 48, "hours_behind": 12}),
    ("get_interest_rates", {}),
    ("get_fedwatch_probabilities", {}),
    ("get_bond_yield_spreads", {}),
]

SYMBOL_FETCH_TASKS = [
    # (tool_name, extra_inp) — symbol will be injected
    ("get_technical_indicators", {"timeframe": "D1"}),
    ("get_technical_indicators", {"timeframe": "H4"}),
    ("get_technical_indicators", {"timeframe": "H1"}),
    ("get_technical_indicators", {"timeframe": "M15"}),
    ("get_atr", {"timeframe": "H4"}),
    ("get_price_history", {"timeframe": "H4", "limit": 12}),
    ("get_price_history", {"timeframe": "H1", "limit": 10}),
    ("get_price_history", {"timeframe": "M15", "limit": 8}),
    ("get_swing_points", {"timeframe": "D1", "limit": 4}),
    ("get_swing_points", {"timeframe": "H4", "limit": 6}),
    ("get_swing_points", {"timeframe": "M15", "limit": 6}),
    ("get_structure_breaks", {"timeframe": "D1"}),
    ("get_structure_breaks", {"timeframe": "H4"}),
    ("get_structure_breaks", {"timeframe": "M15"}),
    ("get_smc_zones", {"timeframe": "H4"}),
    ("get_smc_zones", {"timeframe": "M15"}),
    ("get_fibonacci_levels", {"timeframe": "H4"}),
    ("get_liquidity_sweep_context", {}),
    ("get_macro_bias_score", {}),
    ("get_volume_profile_context", {}),
    ("get_volatility_regime", {"timeframe": "H4"}),
    ("get_daily_range_context", {}),
]


class _Stage2FormattersComponent:
    """Engine penyusun (bundler) data teknikal untuk 1 simbol ke dalam format teks tunggal."""

    def __init__(
        self,
        session: Any,
        settings: Optional[dict] = None,
        shared_global_cache: Optional[dict[str, Any]] = None,
        read_only: bool = False,
    ):
        self.settings = settings or {}
        self.executor = ToolExecutor(session, self.settings)
        self._shared_global_cache: dict[str, Any] = shared_global_cache if shared_global_cache is not None else {}
        self.read_only = bool(read_only or self.settings.get("trading", {}).get("is_backtest", False))

    @staticmethod
    def _format_fetch_error(name: str, err: Exception) -> str:
        msg = str(err).strip()
        return f"{name}: {msg[:40]}" if msg else f"{name}: {type(err).__name__}"

    @classmethod
    def get_symbol_precision(cls, symbol: str) -> int:
        """Determines price precision dynamically using canonical InstrumentSpec SSOT."""
        if not symbol:
            return 5
        sym = symbol.upper().strip().replace("/", "")
        try:
            from monika.domain.risk.instruments.instruments import get_instrument_spec

            spec = get_instrument_spec(sym)
            if spec is not None and spec.digits is not None:
                return int(spec.digits)
        except Exception as exc:
            logger.debug("Stage2 formatter symbol digits lookup skipped for %s: %s", sym, exc)
        return 5 if "USD" in sym and sym not in ("XAUUSD", "BTCUSD") else (3 if "JPY" in sym else 4)

    def _compress_history(self, history: Any, symbol: Optional[str] = None) -> str:
        """Kompresi data OHLCV menjadi teks yang sangat ringkas dengan presisi dinamis."""
        if not history:
            return ""

        bars: list = []
        sym: str = symbol or ""
        if isinstance(history, list):
            bars = history
        elif isinstance(history, dict):
            bars = history.get("bars", [])
            sym = symbol or history.get("symbol", "")
        else:
            return ""

        if not bars or not isinstance(bars, list):
            return ""

        prec = self.get_symbol_precision(sym)

        # Gunakan format CSV minimal: time,O,H,L,C,V
        lines = ["time,O,H,L,C,V"]
        for b in bars[-15:]:  # Batasi 15 bar terakhir untuk efisiensi token
            if not isinstance(b, dict):
                continue
            raw_t = str(b.get("time", ""))
            if "T" in raw_t:
                parts = raw_t.split("T")
                t = parts[0][5:] + " " + parts[1][:5]
            elif " " in raw_t:
                parts = raw_t.split(" ")
                t = parts[0][5:] + " " + parts[1][:5]
            else:
                t = raw_t[-11:]

            try:
                o = float(b.get("open", 0.0))
                h = float(b.get("high", 0.0))
                l = float(b.get("low", 0.0))
                c = float(b.get("close", 0.0))
                v = int(b.get("tick_volume", b.get("volume", 0)))
                lines.append(f"{t},{o:.{prec}f},{h:.{prec}f},{l:.{prec}f},{c:.{prec}f},{v}")
            except Exception as exc:
                logger.debug("Skipping malformed OHLCV bar in formatter: %s", exc)
                continue

        return "\n".join(lines)

    def _format_technical_readable(self, value: dict) -> str:
        """Format indicators as human-readable summary with direction/delta context."""
        if not isinstance(value, dict):
            return self._compress_json(value)
        indicators = value.get("indicators", value)
        if not isinstance(indicators, dict):
            return self._compress_json(value)

        lines = []
        tf = value.get("timeframe", "")
        ts = value.get("timestamp", "")
        if ts:
            lines.append(f"Snapshot ({tf}): {ts}")

        for name, item in indicators.items():
            if not isinstance(item, dict):
                lines.append(f"• {name}: {item}")
                continue

            val = item.get("value")
            prev = item.get("prev")
            direction = item.get("direction")
            arrow = "▲" if direction == "rising" else "▼" if direction == "falling" else "→"
            dir_str = f" [{arrow} {direction}]" if direction else ""

            series = item.get("series")
            series_str = ""
            if series and isinstance(series, list) and len(series) > 1:
                if all(isinstance(s, (int, float)) for s in series):
                    compact_s = [str(s) for s in series[-10:]]
                    series_str = f" | {len(series)}-bar trend: [{', '.join(compact_s)}]"
                elif all(isinstance(s, dict) for s in series):
                    k0 = next(iter(series[0].keys()), "")
                    if k0:
                        compact_s = [f"{s.get(k0)}" for s in series[-10:]]
                        series_str = f" | {len(series)}-bar {k0}: [{', '.join(compact_s)}]"

            if isinstance(val, dict):
                parts = []
                for k, v in val.items():
                    if v is not None:
                        parts.append(f"{k}={v}")
                lines.append(f"• {name}: {', '.join(parts)}{dir_str}{series_str}")
            elif isinstance(val, (int, float)):
                prev_str = f" (prev: {prev})" if prev is not None else ""
                lines.append(f"• {name}: {val}{prev_str}{dir_str}{series_str}")
            else:
                lines.append(f"• {name}: {val}{dir_str}{series_str}")

        return "\n".join(lines)

    def _format_calendar_compact(self, value: dict, symbol: str) -> str:
        """Compact tabular formatting of high/medium economic events relevant to target symbol."""
        if not isinstance(value, dict):
            return self._compress_json(value)
        events = value.get("events", [])
        if not isinstance(events, list) or not events:
            return "No upcoming high/medium impact events."

        sym_clean = symbol.upper().replace("/", "")
        relevant_currs = set()
        if len(sym_clean) == 6:
            relevant_currs.add(sym_clean[:3])
            relevant_currs.add(sym_clean[3:])
        elif "USD" in sym_clean:
            relevant_currs.add("USD")
        elif "BTC" in sym_clean:
            relevant_currs.add("USD")

        filtered = []
        for ev in events:
            curr = str(ev.get("currency") or ev.get("country") or "").upper()
            if not relevant_currs or curr in relevant_currs or curr in ("USD", "ALL"):
                time_str = str(ev.get("time") or ev.get("event_time") or "")
                if "T" in time_str:
                    time_str = time_str.split("T")[-1][:5]
                name = str(ev.get("event") or ev.get("name") or "")[:35]
                impact = str(ev.get("impact") or "MED")[:4].upper()
                act = ev.get("actual")
                fc = ev.get("forecast")
                prev = ev.get("previous")
                filtered.append(
                    f"{time_str} | {curr:<3} | {impact:<4} | {name:<35} | A:{act or '-'} F:{fc or '-'} P:{prev or '-'}"
                )

        if not filtered:
            return "No upcoming events for target currencies."

        return "\n".join(filtered[:15])

    def _format_smc_compact(self, value: dict) -> str:
        """Compact representation of SMC zones (Order Blocks, FVGs, S/R)."""
        if not isinstance(value, dict):
            return self._compress_json(value)

        tf = value.get("timeframe", "")
        lines = []
        if tf:
            lines.append(f"Timeframe: {tf}")

        obs = value.get("order_blocks", [])
        if isinstance(obs, list) and obs:
            unmitigated = []
            for ob in obs:
                if not ob.get("mitigated", False):
                    direction = (ob.get("type") or ob.get("direction") or "").upper()
                    p_low = ob.get("price_low") if ob.get("price_low") is not None else ob.get("low")
                    p_high = ob.get("price_high") if ob.get("price_high") is not None else ob.get("high")
                    tf_str = f"[{ob.get('timeframe')}] " if ob.get("timeframe") else ""
                    unmitigated.append(f"{tf_str}{direction} [{p_low}-{p_high}]")
                    if len(unmitigated) >= 6:
                        break
            if unmitigated:
                lines.append(f"order_blocks (unmitigated): {', '.join(unmitigated)}")

        fvgs = value.get("fair_value_gaps") or value.get("fvg_zones", [])
        if isinstance(fvgs, list) and fvgs:
            unfilled = []
            for fvg in fvgs:
                if not fvg.get("filled", False):
                    direction = (fvg.get("type") or fvg.get("direction") or "").upper()
                    gap_low = fvg.get("gap_low") if fvg.get("gap_low") is not None else fvg.get("bottom")
                    gap_high = fvg.get("gap_high") if fvg.get("gap_high") is not None else fvg.get("top")
                    tf_str = f"[{fvg.get('timeframe')}] " if fvg.get("timeframe") else ""
                    unfilled.append(f"{tf_str}{direction} [{gap_low}-{gap_high}]")
                    if len(unfilled) >= 6:
                        break
            if unfilled:
                lines.append(f"fair_value_gaps (unfilled): {', '.join(unfilled)}")

        srs = value.get("sr_zones", [])
        if isinstance(srs, list) and srs:
            sr_strs = [f"[{sr.get('price_low')}-{sr.get('price_high')}]" for sr in srs[:5]]
            lines.append(f"S/R Zones: {', '.join(sr_strs)}")

        return "\n".join(lines) if lines else "No active SMC zones detected."

    def _format_structure_breaks_compact(self, value: dict) -> str:
        """Compact representation of Market Structure Breaks (BOS / CHOCH)."""
        if not isinstance(value, dict):
            return self._compress_json(value)

        breaks = value.get("breaks", [])
        tf = value.get("timeframe", "")
        if not isinstance(breaks, list) or not breaks:
            return f"[{tf}] No recent structure breaks detected."

        items = []
        for b in breaks[:5]:
            b_type = str(b.get("type", "BOS")).upper()
            dir_str = str(b.get("direction", "")).capitalize()
            p = b.get("price") or b.get("broken_price")
            t_str = str(b.get("formed_at", ""))
            if "T" in t_str:
                t_str = t_str.split("T")[-1][:5]
            items.append(f"{b_type} {dir_str} @ {p} ({t_str})")

        return f"[{tf}] " + " | ".join(items)

    def _format_swing_points_compact(self, value: dict) -> str:
        """Compact representation of Swing Highs and Lows."""
        if not isinstance(value, dict):
            return self._compress_json(value)

        tf = value.get("timeframe", "")
        highs = value.get("swing_highs", [])
        lows = value.get("swing_lows", [])

        parts = []
        if isinstance(highs, list) and highs:
            h_strs = [str(h.get("price") if isinstance(h, dict) else h) for h in highs[:4]]
            parts.append(f"Highs: [{', '.join(h_strs)}]")
        if isinstance(lows, list) and lows:
            l_strs = [str(l.get("price") if isinstance(l, dict) else l) for l in lows[:4]]
            parts.append(f"Lows: [{', '.join(l_strs)}]")

        return f"[{tf}] " + " | ".join(parts) if parts else f"[{tf}] No swing points recorded."

    def _compress_json(self, data: dict) -> str:
        """Hapus whitespace dan key yang tidak penting."""
        if not data:
            return "{}"

        import re

        data_str = json.dumps(data, separators=(",", ":"))
        # Hapus milidetik dan zone offset
        return re.sub(r"T(\d{2}:\d{2}):\d{2}(?:\.\d+)?(?:Z|[+-]\d{2}:\d{2})?", r" \1", data_str)

    def _check_bundle_freshness(self, data: dict, now: datetime) -> list[str]:
        """Validate timestamps of fetched data."""
        warnings = []
        is_forex_closed = False
        try:
            from monika.application.validation.data_validator import is_forex_market_closed

            is_forex_closed = is_forex_market_closed(now)
        except Exception as exc:
            logger.debug("Stage2 formatter forex session check skipped: %s", exc)

        # Monday morning D1 tolerance: Friday close bar is ~72-84h old
        d1_max_age = 84.0 if now.weekday() == 0 else 36.0
        check_configs = [("M15", 1.5), ("H1", 3.0), ("H4", 6.0), ("D1", d1_max_age)]

        for check_tf, max_age_hours in check_configs:
            ohlcv_key = (
                f"get_price_history_{check_tf}"
                if f"get_price_history_{check_tf}" in data
                else (f"price_history_{check_tf}_recent" if f"price_history_{check_tf}_recent" in data else None)
            )
            if ohlcv_key and ohlcv_key in data:
                raw_entry = data[ohlcv_key]
                bars = (
                    raw_entry.get("bars", [])
                    if isinstance(raw_entry, dict)
                    else (raw_entry if isinstance(raw_entry, list) else [])
                )
                if bars and isinstance(bars[-1], dict):
                    last_bar_time_str = bars[-1].get("time", "")
                    try:
                        last_bar_time = datetime.fromisoformat(last_bar_time_str.replace("Z", "+00:00"))
                        if last_bar_time.tzinfo is None:
                            last_bar_time = last_bar_time.replace(tzinfo=timezone.utc)
                        age_hours = (now - last_bar_time).total_seconds() / 3600
                        # Skip staleness warning if market is closed (weekend) for non-crypto
                        if age_hours > max_age_hours and not is_forex_closed:
                            warnings.append(
                                f"[PERINGATAN] {check_tf} OHLCV last bar is {age_hours:.1f}h old "
                                f"(limit={max_age_hours}h) — MT5 may be disconnected!"
                            )
                    except Exception as exc:
                        logger.debug(
                            "Stage2 formatter candle freshness warning check skipped for %s: %s",
                            check_tf,
                            exc,
                        )
        return warnings


_Stage2FormattersMixin = _Stage2FormattersComponent
