"""
Deterministic Market Data Ground-Truth Snapshot.

Computes exact OHLCV + key indicators from raw data WITHOUT LLM involvement.
Injected into analysis context as immutable ground truth that overrides
any conflicting LLM-generated metrics.
"""

import json
import logging
from datetime import datetime, timezone
from typing import Any, Dict, Optional

from monika.domain.ports.analysis_repository import get_analysis_data_port

logger = logging.getLogger("TradingAgent.MarketSnapshot")


class VerifiedMarketSnapshot:
    """Compute deterministic price/indicator ground truth."""

    async def compute(
        self,
        symbol: str,
        session: Any,
        as_of: Optional[datetime] = None,
        timeframe: str = "H1",
    ) -> Dict[str, Any]:
        """
        Compute verified snapshot from raw DB data.
        No LLM, no estimation, no hallucination possible.
        """
        now = as_of or datetime.now(timezone.utc)
        sym = symbol.strip().upper().replace("/", "")

        if as_of is None:
            from monika.application.services.market_snapshot_service import MarketSnapshotService

            cached_snap = MarketSnapshotService.get_instance().get_snapshot(sym, timeframe, max_age_seconds=180.0)
            if cached_snap is not None:
                d = cached_snap.to_dict()
                d["note"] = (
                    "GROUND TRUTH — computed from raw data, no LLM involvement. "
                    "If ANY of your generated values conflict with these, "
                    "you MUST use these values instead."
                )
                return d

        port = get_analysis_data_port(session)
        ohlcv_rows = await port.get_ohlcv_bars(sym, timeframe, limit=1, as_of=now) if port is not None else []
        if not ohlcv_rows and port is not None:
            ohlcv_rows = await port.get_ohlcv_bars(sym, "H1", limit=1, as_of=now)
        ohlcv_row = ohlcv_rows[-1] if ohlcv_rows else None

        ind_rows = (
            await port.get_latest_indicators_batch(sym, timeframe=timeframe, limit=20, as_of=now)
            if port is not None
            else []
        )
        if not ind_rows and port is not None:
            ind_rows = await port.get_latest_indicators_batch(sym, timeframe=None, limit=20, as_of=now)

        snapshot = {
            "symbol": sym,
            "verified_at": now.isoformat(),
            "_ground_truth": True,
            "note": (
                "GROUND TRUTH — computed from raw data, no LLM involvement. "
                "If ANY of your generated values conflict with these, "
                "you MUST use these values instead."
            ),
        }

        if ohlcv_row:
            ts = ohlcv_row.get("timestamp")
            snapshot.update(
                {
                    "latest_close": float(ohlcv_row["close"]) if ohlcv_row.get("close") is not None else None,
                    "latest_high": float(ohlcv_row["high"]) if ohlcv_row.get("high") is not None else None,
                    "latest_low": float(ohlcv_row["low"]) if ohlcv_row.get("low") is not None else None,
                    "latest_open": float(ohlcv_row["open"]) if ohlcv_row.get("open") is not None else None,
                    "bar_timestamp": ts.isoformat()
                    if ts is not None and hasattr(ts, "isoformat")
                    else (str(ts) if ts else None),
                }
            )

        for ind in ind_rows:
            try:
                name_key = str(ind["indicator_name"]).lower()
                raw_vj = ind.get("value_json")
                val = json.loads(raw_vj) if isinstance(raw_vj, str) else raw_vj
                if isinstance(val, (int, float)):
                    if name_key not in snapshot:
                        snapshot[name_key] = round(float(val), 5)
                elif isinstance(val, dict):
                    for subk, subv in val.items():
                        full_k = f"{name_key}_{subk}"
                        if full_k not in snapshot:
                            if isinstance(subv, (int, float)):
                                snapshot[full_k] = round(float(subv), 5)
                            else:
                                snapshot[full_k] = subv
                else:
                    if name_key not in snapshot:
                        snapshot[name_key] = val
            except Exception:
                logging.getLogger("monika.suppressed").debug("suppressed")

        # On-the-fly fallback: compute basic indicators if missing in DB and OHLCV exists
        has_rsi = any(k.startswith("rsi") for k in snapshot)
        has_atr = any(k.startswith("atr") for k in snapshot)
        if (not has_rsi or not has_atr) and ohlcv_row is not None:
            try:
                await self._compute_fallback_indicators(session, sym, timeframe, now, snapshot)
            except Exception as ex:
                logger.debug(f"Indicator fallback computation skipped: {ex}")

        return snapshot

    async def _compute_fallback_indicators(
        self, session: Any, symbol: str, timeframe: str, now: datetime, snapshot: Dict[str, Any]
    ) -> None:
        """Compute deterministic RSI and ATR if not present in database."""
        port = get_analysis_data_port(session)
        try:
            bars = (
                list(reversed(await port.get_ohlcv_bars(symbol, timeframe, limit=30, as_of=now)))
                if port is not None
                else []
            )
        except Exception:
            return

        if len(bars) < 15:
            return

        # Sort chronologically & synchronize lengths across OHLC
        valid_bars = [
            b for b in bars if b.get("close") is not None and b.get("high") is not None and b.get("low") is not None
        ]
        if len(valid_bars) < 15:
            return
        valid_bars = sorted(valid_bars, key=lambda b: b["timestamp"])
        closes = [float(b["close"]) for b in valid_bars]
        highs = [float(b["high"]) for b in valid_bars]
        lows = [float(b["low"]) for b in valid_bars]

        # ATR 14
        if "atr_14" not in snapshot and len(highs) >= 15:
            trs = []
            for i in range(1, len(highs)):
                hl = highs[i] - lows[i]
                hc = abs(highs[i] - closes[i - 1])
                lc = abs(lows[i] - closes[i - 1])
                trs.append(max(hl, hc, lc))
            if len(trs) >= 14:
                atr_val = sum(trs[-14:]) / 14.0
                snapshot["atr_14"] = round(atr_val, 5)

        # RSI 14
        if "rsi_14" not in snapshot and len(closes) >= 15:
            gains, losses = [], []
            for i in range(1, len(closes)):
                diff = closes[i] - closes[i - 1]
                if diff >= 0:
                    gains.append(diff)
                    losses.append(0.0)
                else:
                    gains.append(0.0)
                    losses.append(abs(diff))
            if len(gains) >= 14:
                avg_gain = sum(gains[-14:]) / 14.0
                avg_loss = sum(losses[-14:]) / 14.0
                if avg_loss == 0:
                    snapshot["rsi_14"] = 100.0
                else:
                    rs = avg_gain / avg_loss
                    snapshot["rsi_14"] = round(100.0 - (100.0 / (1.0 + rs)), 2)

    @staticmethod
    def format_as_markdown(snapshot: Dict[str, Any]) -> str:
        """Format snapshot menjadi block markdown terstruktur untuk prompt injeksi."""
        sym = snapshot.get("symbol", "N/A")
        ts = snapshot.get("bar_timestamp", snapshot.get("verified_at", "N/A"))
        c = snapshot.get("latest_close", "N/A")
        h = snapshot.get("latest_high", "N/A")
        l = snapshot.get("latest_low", "N/A")
        o = snapshot.get("latest_open", "N/A")
        rsi = snapshot.get("rsi_14", "N/A")
        atr = snapshot.get("atr_14", "N/A")

        lines = [
            "### DETERMINISTIC MARKET GROUND TRUTH (DO NOT OVERRIDE)",
            f"- **Symbol**: {sym} | **Bar Timestamp**: {ts}",
            f"- **Price Action**: Close={c}, High={h}, Low={l}, Open={o}",
            f"- **Verified Indicators**: RSI(14)={rsi}, ATR(14)={atr}",
            "**Rule**: Any LLM statement conflicting with these values is strictly invalid.",
        ]
        return "\n".join(lines)

    @staticmethod
    def validate_plan_against_snapshot(plan: Dict[str, Any], snapshot: Dict[str, Any]) -> tuple[bool, list[str]]:
        """
        Validasi matematis trade plan terhadap snapshot pasar.
        Mencegah error halusinasi harga entry, SL, dan TP yang tidak masuk akal.
        """
        issues = []
        close = snapshot.get("latest_close")
        if close is None:
            return False, ["Missing latest_close in market snapshot (Fail-Closed)."]

        action = str(plan.get("action", plan.get("decision", plan.get("direction", "")))).upper()
        if action not in ("BUY", "SELL"):
            return True, []

        entry = plan.get("entry_price") or close
        sl = plan.get("stop_loss")
        tp = plan.get("take_profit")

        # Entry divergence check (ATR-bounded or 2% cap for market orders)
        order_type = str(plan.get("order_type", "MARKET")).upper()
        atr_val = snapshot.get("atr_14")
        max_drift = (
            max(float(atr_val) * 1.5, close * 0.02) if (atr_val is not None and float(atr_val) > 0) else (close * 0.02)
        )
        if "MARKET" in order_type and abs(entry - close) > max_drift:
            issues.append(
                f"Market order entry {entry} diverges {abs(entry - close):.5f} from current price {close} "
                f"(max allowed drift: {max_drift:.5f})"
            )

        # SL / TP directional consistency (Fail-Closed: mandatory SL and TP)
        if sl is None:
            issues.append(f"{action} order missing mandatory stop_loss (Fail-Closed).")
        if tp is None:
            issues.append(f"{action} order missing mandatory take_profit (Fail-Closed).")

        if action == "BUY":
            if sl is not None and sl >= entry:
                issues.append(f"BUY order SL ({sl}) must be below entry price ({entry})")
            if tp is not None and tp <= entry:
                issues.append(f"BUY order TP ({tp}) must be above entry price ({entry})")
        elif action == "SELL":
            if sl is not None and sl <= entry:
                issues.append(f"SELL order SL ({sl}) must be above entry price ({entry})")
            if tp is not None and tp >= entry:
                issues.append(f"SELL order TP ({tp}) must be below entry price ({entry})")

        return len(issues) == 0, issues
