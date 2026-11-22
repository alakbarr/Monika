# ==============================================================================
# File: application/analysis/grounding/market_grounding.py
# Monika Pre-Execution Market Grounding & Anti-Hallucination Engine
# ==============================================================================

"""
Pre-Execution Market Grounding:
Extracts empirical OHLCV price action and generates Markdown tables of absolute
ground truth. Injected into agent system prompts and fact sheets to eliminate
cutoff hallucinations and anchor LLMs in live price levels.
"""

from __future__ import annotations

import logging
from datetime import datetime, timezone
from types import SimpleNamespace
from typing import Any, List, Optional, Sequence

import pandas as pd

from monika.domain.ports.analysis_repository import get_analysis_data_port

logger = logging.getLogger("TradingAgent.Grounding")


class MarketGroundingEngine:
    """Extracts empirical market realities and constructs Ground Truth prompt context."""

    @classmethod
    async def build_grounding_table(
        cls,
        symbol: Any,
        session: Any = None,
        days_back: int = 30,
        repository: Any = None,
        as_of: Optional[datetime] = None,
    ) -> str:
        """Constructs Markdown Ground Truth section for prompt injection via MarketDataRepository."""
        if not symbol and not session:
            return ""

        # Seamlessly support both (symbol, session, ...) and (session, symbol, ...) signatures,
        # including multi-symbol lists/tuples.
        if isinstance(symbol, (list, tuple)):
            tables = []
            for s in symbol:
                tbl = await cls.build_grounding_table(
                    symbol=s, session=session, days_back=days_back, repository=repository, as_of=as_of
                )
                if tbl:
                    tables.append(tbl)
            return "\n".join(tables)
        if isinstance(session, (list, tuple)):
            tables = []
            for s in session:
                tbl = await cls.build_grounding_table(
                    symbol=s, session=symbol, days_back=days_back, repository=repository, as_of=as_of
                )
                if tbl:
                    tables.append(tbl)
            return "\n".join(tables)

        if isinstance(symbol, str):
            sym = symbol
            sess = session
        else:
            sess = symbol
            sym = str(session) if session else ""

        if not sym:
            return ""

        norm_sym = sym.upper().replace("/", "")
        repo = repository

        from monika.core.primitives import clock

        effective_as_of = as_of or clock.get_simulated_now() or clock.now()
        rows: Sequence[Any] = []
        if repo is not None and hasattr(repo, "get_recent_bars"):
            try:
                bars = await repo.get_recent_bars(norm_sym, timeframe="D1", limit=days_back, as_of=effective_as_of)
                if not bars:
                    bars = await repo.get_recent_bars(
                        norm_sym, timeframe="H4", limit=min(days_back * 6, 120), as_of=effective_as_of
                    )
                rows = bars or []
            except Exception as e:
                logger.warning(f"[MarketGroundingEngine] Failed fetching bars from repository for {norm_sym}: {e}")
        elif sess is not None:
            try:
                port = get_analysis_data_port(sess)
                if port is not None:
                    raw_bars = await port.get_ohlcv_bars(
                        norm_sym, timeframe="D1", limit=days_back, as_of=effective_as_of
                    )
                    if not raw_bars:
                        raw_bars = await port.get_ohlcv_bars(
                            norm_sym, timeframe="H4", limit=min(days_back * 6, 120), as_of=effective_as_of
                        )
                    rows = [SimpleNamespace(**b) for b in raw_bars]
            except Exception as e:
                logger.warning(
                    f"[MarketGroundingEngine] Failed fetching bars from AnalysisDataPort for {norm_sym}: {e}"
                )

        if not rows:
            return ""

        closes = [float(r.close) for r in rows]
        highs = [float(r.high) for r in rows]
        lows = [float(r.low) for r in rows]

        if not closes or not highs or not lows:
            return ""

        decimals = 3 if "JPY" in norm_sym else (2 if any(c in norm_sym for c in ("BTC", "XAU", "XTI", "XBR")) else 4)
        last_close = closes[-1]
        period_high = max(highs)
        period_low = min(lows)

        if sess is not None:
            try:
                port = get_analysis_data_port(sess)
                m15_list = (
                    await port.get_ohlcv_bars(norm_sym, timeframe="M15", limit=1, as_of=effective_as_of)
                    if port is not None
                    else []
                )
                latest_m15 = SimpleNamespace(**m15_list[0]) if m15_list else None
                if latest_m15:
                    last_close = float(latest_m15.close)
                    closes[-1] = last_close
                    today_start = datetime(
                        effective_as_of.year, effective_as_of.month, effective_as_of.day, tzinfo=timezone.utc
                    )
                    today_m15_raw = (
                        await port.get_ohlcv_bars_window(
                            norm_sym,
                            timeframe="M15",
                            start_time=today_start,
                            end_time=effective_as_of,
                            limit=200,
                        )
                        if port is not None
                        else []
                    )
                    today_m15 = [SimpleNamespace(**b) for b in today_m15_raw]
                    if today_m15:
                        t_high = float(max(b.high for b in today_m15))
                        t_low = float(min(b.low for b in today_m15))
                        highs[-1] = t_high
                        lows[-1] = t_low
                        period_high = max(highs)
                        period_low = min(lows)
            except Exception as m15_err:
                logger.debug(f"[MarketGroundingEngine] M15 intraday adjustment skip: {m15_err}")

        total_range = period_high - period_low
        range_pos_pct = round(((last_close - period_low) / max(total_range, 1e-9)) * 100.0, 1)

        pct_change = round(((last_close - closes[0]) / max(closes[0], 1e-9)) * 100.0, 2)
        trend_str = f"+{pct_change}% (BULLISH)" if pct_change > 0 else f"{pct_change}% (BEARISH)"

        ref_ts = as_of
        if ref_ts is None and rows and isinstance(getattr(rows[-1], "timestamp", None), datetime):
            ref_ts = rows[-1].timestamp

        if isinstance(ref_ts, datetime):
            if ref_ts.tzinfo is None:
                ref_ts = ref_ts.replace(tzinfo=timezone.utc)
            else:
                ref_ts = ref_ts.astimezone(timezone.utc)
            gen_at_str = ref_ts.strftime("%Y-%m-%d %H:%M:%S UTC")
        else:
            gen_at_str = datetime.now(timezone.utc).strftime("%Y-%m-%d %H:00:00 UTC")

        sections: List[str] = [
            "## Ground Truth — Empirical Market Context (Strict Anchor)",
            f"*Generated at: {gen_at_str}*",
            "You MUST treat the prices below as absolute ground truth. Do not invent or assume historical prices.\n",
            f"### {norm_sym} (Recent {days_back}-Day Context)",
            f"- **Current Reference Price**: `{last_close:,.{decimals}f}`",
            f"- **Observed Range**: `{period_low:,.{decimals}f}` — `{period_high:,.{decimals}f}` (Span: `{total_range:,.{decimals}f}`)",
            f"- **Position in Range**: `{range_pos_pct}%` from range low",
            f"- **Period Net Return**: `{trend_str}`\n",
            "| Date | Open | High | Low | Close | Volume |",
            "| :--- | :--- | :--- | :--- | :--- | :--- |",
        ]

        recent_rows = list(rows)[-5:]
        for idx, r in enumerate(recent_rows):
            ts = getattr(r, "timestamp", None)
            d_str = ts.strftime("%Y-%m-%d") if isinstance(ts, datetime) else "N/A"
            o_val = float(getattr(r, "open", 0.0) or 0.0)
            h_val = float(getattr(r, "high", 0.0) or 0.0)
            l_val = float(getattr(r, "low", 0.0) or 0.0)
            c_val = float(getattr(r, "close", 0.0) or 0.0)
            v_val = float(getattr(r, "volume", 0.0) or 0.0)
            if idx == len(recent_rows) - 1 and closes[-1] == last_close:
                c_val = last_close
                h_val = highs[-1]
                l_val = lows[-1]
            sections.append(
                f"| {d_str} | {o_val:.{decimals}f} | {h_val:.{decimals}f} | {l_val:.{decimals}f} | {c_val:.{decimals}f} | {v_val:,.0f} |"
            )

        return "\n".join(sections) + "\n"

    @classmethod
    def format_grounding_from_df(
        cls,
        symbol: str,
        df: Optional[pd.DataFrame],
        as_of: Optional[datetime] = None,
    ) -> str:
        """Constructs Markdown Ground Truth section directly from an OHLCV DataFrame."""
        if df is None or df.empty:
            return ""
        norm_sym = symbol.upper().replace("/", "")
        closes = [float(x) for x in df["close"]]
        highs = [float(x) for x in df["high"]]
        lows = [float(x) for x in df["low"]]
        if not closes or not highs or not lows:
            return ""

        last_close = closes[-1]
        period_high = max(highs)
        period_low = min(lows)
        total_range = period_high - period_low
        range_pos_pct = round(((last_close - period_low) / max(total_range, 1e-9)) * 100.0, 1)
        pct_chg = round(((last_close - closes[0]) / max(closes[0], 1e-9)) * 100.0, 2)
        trend_str = f"+{pct_chg}% (BULLISH)" if pct_chg > 0 else f"{pct_chg}% (BEARISH)"

        ref_ts = as_of
        if ref_ts is None and hasattr(df, "index") and len(df.index) > 0:
            last_idx = df.index[-1]
            if isinstance(last_idx, datetime):
                ref_ts = last_idx
            else:
                pydt_fn = getattr(last_idx, "to_pydatetime", None)
                if callable(pydt_fn):
                    try:
                        pydt_val = pydt_fn()
                        if isinstance(pydt_val, datetime):
                            ref_ts = pydt_val
                    except Exception:
                        logging.getLogger("monika.suppressed").debug("suppressed")

        if isinstance(ref_ts, datetime):
            if ref_ts.tzinfo is None:
                ref_ts = ref_ts.replace(tzinfo=timezone.utc)
            else:
                ref_ts = ref_ts.astimezone(timezone.utc)
            gen_at_str = ref_ts.strftime("%Y-%m-%d %H:%M:%S UTC")
        else:
            gen_at_str = datetime.now(timezone.utc).strftime("%Y-%m-%d %H:00:00 UTC")

        sections = [
            "## Ground Truth — Empirical Market Context (Strict Anchor)",
            f"*Generated at: {gen_at_str}*",
            "You MUST treat the prices below as absolute ground truth. Do not invent or assume historical prices.\n",
            f"### {norm_sym} (Empirical Regime Context)",
            f"- **Current Reference Price**: `{last_close:,.4f}`",
            f"- **Observed Range**: `{period_low:,.4f}` — `{period_high:,.4f}` (Span: `{total_range:,.4f}`)",
            f"- **Position in Range**: `{range_pos_pct}%` from range low",
            f"- **Period Net Return**: `{trend_str}`\n",
            "| Date | Open | High | Low | Close | Volume |",
            "| :--- | :--- | :--- | :--- | :--- | :--- |",
        ]
        recent = df.tail(5)
        for row in recent.itertuples():
            d_str = str(row[0])[:10]
            o_val = float(str(getattr(row, "open", 0.0)))
            h_val = float(str(getattr(row, "high", 0.0)))
            l_val = float(str(getattr(row, "low", 0.0)))
            c_val = float(str(getattr(row, "close", 0.0)))
            vol_val = float(str(getattr(row, "volume", 0.0) or 0.0))
            sections.append(f"| {d_str} | {o_val:.4f} | {h_val:.4f} | {l_val:.4f} | {c_val:.4f} | {vol_val:,.0f} |")
        return "\n".join(sections)
