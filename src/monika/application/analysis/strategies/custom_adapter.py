"""Runtime adapter bridging validated Custom Strategies into StrategyRegistry & EdgeStrategyRunner."""

from __future__ import annotations

import hmac
import hashlib
import json
import logging
import math
from collections.abc import Mapping
from datetime import datetime, timedelta, timezone
from typing import Any, Optional

import pandas as pd

from monika.application.analysis.strategies.base_strategy import (
    _TIMEFRAME_DELTAS,
    CandleDict,
    EdgeSignal,
    EdgeStrategy,
)
from monika.application.backtest.visual_strategy_compiler import (
    compute_causal_indicator_matrix,
    evaluate_visual_signals,
)
from monika.application.scheduler.user_strategy_sandbox import run_custom_python_strategy_sandbox
from monika.domain.risk.mode_resolver import resolve_paper_trading_enabled

logger = logging.getLogger("TradingAgent.CustomEdgeStrategyAdapter")


def compute_custom_strategy_code_hash(
    mode: str,
    visual_rules: Mapping[str, Any] | None,
    python_code: str | None,
) -> str:
    """Compute canonical SHA-256 hex digest of a custom strategy's executable definition."""
    payload = {
        "mode": str(mode or "visual").strip().lower(),
        "visual_rules": dict(visual_rules) if isinstance(visual_rules, Mapping) else {},
        "python_code": str(python_code or ""),
    }
    raw = json.dumps(payload, sort_keys=True, separators=(",", ":")).encode("utf-8")
    return hashlib.sha256(raw).hexdigest()


def _candles_to_dataframe(candles: list[CandleDict]) -> Optional[pd.DataFrame]:
    rows: list[dict[str, Any]] = []
    timestamps: list[datetime] = []
    for idx, c in enumerate(candles):
        ts = EdgeStrategy.parse_candle_utc(c.get("timestamp"))
        if ts is None:
            ts = datetime(2020, 1, 1, tzinfo=timezone.utc) + timedelta(hours=idx)
        o, h, l_, cl = float(c["open"]), float(c["high"]), float(c["low"]), float(c["close"])
        v = float(c.get("volume") or 0.0)
        if not (math.isfinite(o) and math.isfinite(h) and math.isfinite(l_) and math.isfinite(cl) and math.isfinite(v)):
            return None
        timestamps.append(ts)
        rows.append({"open": o, "high": h, "low": l_, "close": cl, "volume": v})
    df = pd.DataFrame(rows, index=pd.DatetimeIndex(timestamps, tz=timezone.utc))
    return df


def _resolve_sl_tp(
    *,
    direction: str,
    entry_price: float,
    sig_dict: Mapping[str, Any],
    risk_cfg: Mapping[str, Any],
    atr_val: Optional[float],
) -> Optional[tuple[float, float]]:
    sig_sl = sig_dict.get("stop_loss")
    sig_tp = sig_dict.get("take_profit")
    if isinstance(sig_sl, (int, float)) and isinstance(sig_tp, (int, float)):
        sl_f, tp_f = float(sig_sl), float(sig_tp)
        if math.isfinite(sl_f) and math.isfinite(tp_f) and sl_f > 0 and tp_f > 0:
            if direction == "buy" and sl_f < entry_price < tp_f:
                return sl_f, tp_f
            if direction == "sell" and tp_f < entry_price < sl_f:
                return sl_f, tp_f
        return None

    sl_mode = str(risk_cfg.get("sl_mode") or "atr").lower()
    if sl_mode == "atr" and atr_val is not None and math.isfinite(atr_val) and atr_val > 0:
        sl_dist = atr_val * float(risk_cfg.get("sl_atr_mult", 1.5))
        tp_dist = atr_val * float(risk_cfg.get("tp_atr_mult", 3.0))
    else:
        sl_dist = entry_price * (float(risk_cfg.get("sl_pct", 1.0)) / 100.0)
        tp_dist = entry_price * (float(risk_cfg.get("tp_pct", 2.0)) / 100.0)

    if not (math.isfinite(sl_dist) and math.isfinite(tp_dist)) or sl_dist <= 0 or tp_dist <= 0:
        return None
    if direction == "buy":
        sl, tp = entry_price - sl_dist, entry_price + tp_dist
        return (sl, tp) if sl > 0 and sl < entry_price < tp else None
    sl, tp = entry_price + sl_dist, entry_price - tp_dist
    return (sl, tp) if tp > 0 and tp < entry_price < sl else None


class CustomEdgeStrategyAdapter(EdgeStrategy):
    """EdgeStrategy adapter executing a validated visual or Python custom strategy."""

    strategy_id: str = ""
    _custom_spec: dict[str, Any] = {}
    timeframe: str = "H1"
    cooldown_seconds: float = 3600.0

    def __init__(
        self,
        settings: Optional[dict] = None,
        custom_spec: Optional[Mapping[str, Any]] = None,
        *args: Any,
        **kwargs: Any,
    ) -> None:
        spec = dict(custom_spec) if custom_spec is not None else dict(getattr(self, "_custom_spec", {}) or {})
        if spec.get("strategy_id"):
            self.strategy_id = str(spec["strategy_id"]).strip()
        super().__init__(*args, settings=settings, **kwargs)
        self.mode = str(spec.get("mode") or "visual").strip().lower()
        self.custom_symbol = str(spec.get("symbol") or "").strip().upper()
        self.timeframe = str(spec.get("timeframe") or self.timeframe or "H1").strip().upper()
        raw_vr = spec.get("visual_rules")
        self.visual_rules: Optional[dict[str, Any]] = dict(raw_vr) if isinstance(raw_vr, Mapping) else None
        self.python_code = str(spec.get("python_code") or spec.get("compiled_code") or "")
        self.risk: dict[str, Any] = dict(spec.get("risk") or {})
        self.certified_code_hash: Optional[str] = (
            str(spec["certified_code_hash"]).strip() if spec.get("certified_code_hash") else None
        )
        if self.custom_symbol:
            self.applicable_symbols = {self.custom_symbol}
        if spec.get("cooldown_seconds") is not None:
            self.cooldown_seconds = max(300.0, float(spec["cooldown_seconds"]))
        else:
            cooldown_bars = max(1, int(self.risk.get("cooldown_bars", 1) or 1))
            tf_secs = _TIMEFRAME_DELTAS.get(self.timeframe, timedelta(hours=1)).total_seconds()
            self.cooldown_seconds = max(300.0, float(cooldown_bars) * tf_secs)

    async def evaluate(
        self,
        session: Any,
        symbol: str,
        settings: dict,
        as_of: Optional[datetime] = None,
    ) -> Optional[EdgeSignal]:
        sym = str(symbol or "").strip().upper()
        if self.applicable_symbols and sym not in self.applicable_symbols:
            return None

        eff_settings = settings or self.settings
        if self.certified_code_hash and not resolve_paper_trading_enabled(eff_settings):
            live_hash = compute_custom_strategy_code_hash(self.mode, self.visual_rules, self.python_code)
            if not hmac.compare_digest(self.certified_code_hash.lower(), live_hash.lower()):
                logger.warning("[%s] Live code hash mismatch (fail-closed)", self.strategy_id)
                return None

        candles = await self.get_historical_candles(
            session, sym, timeframe=self.timeframe, limit=300, as_of=as_of, closed_only=True
        )
        if len(candles) < 30:
            return None

        df = _candles_to_dataframe(candles)
        if df is None:
            return None

        try:
            series_map = compute_causal_indicator_matrix(
                df, symbol=sym, timeframe=self.timeframe, spec_dict=self.visual_rules
            )
            last_idx = len(df) - 1
            if self.mode == "visual" and self.visual_rules is not None:
                raw_signals = evaluate_visual_signals(
                    df,
                    self.visual_rules,
                    symbol=sym,
                    timeframe=self.timeframe,
                    start_index=last_idx,
                    series_map=series_map,
                )
            else:
                if not self.python_code:
                    return None
                opens_arr = df["open"].to_numpy(dtype=float)
                highs_arr = df["high"].to_numpy(dtype=float)
                lows_arr = df["low"].to_numpy(dtype=float)
                closes_arr = df["close"].to_numpy(dtype=float)
                vols_arr = df["volume"].to_numpy(dtype=float)
                serial_bars = [
                    {
                        "timestamp": pd.Timestamp(str(ts)).isoformat(),
                        "open": float(o),
                        "high": float(h),
                        "low": float(lo),
                        "close": float(c),
                        "volume": float(v),
                    }
                    for ts, o, h, lo, c, v in zip(df.index, opens_arr, highs_arr, lows_arr, closes_arr, vols_arr)
                ]
                raw_signals = await run_custom_python_strategy_sandbox(
                    self.python_code,
                    serial_bars,
                    series_map,
                    start_index=last_idx,
                    timeout_seconds=2.0,
                )
        except Exception as exc:
            logger.warning("[%s] Custom strategy evaluation failed (fail-closed): %s", self.strategy_id, exc)
            return None

        if not raw_signals:
            return None
        sig_dict = raw_signals[-1]
        if int(sig_dict.get("bar_index", last_idx)) != last_idx:
            return None

        direction = str(sig_dict.get("direction") or "").strip().lower()
        if direction not in ("buy", "sell"):
            return None

        entry_price = float(df["close"].iloc[-1])
        atr_series = series_map.get("atr_14") or []
        atr_raw = atr_series[-1] if atr_series else None
        atr_val = float(atr_raw) if atr_raw is not None else None
        brackets = _resolve_sl_tp(
            direction=direction,
            entry_price=entry_price,
            sig_dict=sig_dict,
            risk_cfg=self.risk,
            atr_val=atr_val,
        )
        if brackets is None:
            return None
        stop_loss, take_profit = brackets

        signal = EdgeSignal(
            strategy_id=self.strategy_id,
            symbol=sym,
            direction=direction,
            valid=True,
            confidence=float(sig_dict.get("confidence") or 0.75),
            entry_price=entry_price,
            stop_loss=stop_loss,
            take_profit=take_profit,
            factor_family="custom",
            rationale=f"Custom {self.mode} signal on {self.timeframe}",
            timeframe=self.timeframe,
            cooldown_seconds=self.cooldown_seconds,
            meta={
                "orthogonal_portfolio": True,
                "is_custom_strategy": True,
                "pretrade_profile": "custom_certified",
                "timeframe": self.timeframe,
                "cooldown_seconds": self.cooldown_seconds,
            },
        )
        return signal


async def load_custom_strategies_into_registry(
    session: Any,
    settings: Optional[Mapping[str, Any]] = None,
) -> list[str]:
    """Load custom strategies referenced by active profile/settings into StrategyRegistry."""
    from monika.application.analysis.strategies.registry import StrategyRegistry
    from monika.application.bootstrap import resolve_port
    from monika.core.config.custom_strategy_profiles import load_custom_profiles
    from monika.core.config.settings import load_all_config
    from monika.domain.ports.service_market_store_port import ServiceBenchmarkStorePort

    eff_settings = dict(settings) if isinstance(settings, Mapping) else load_all_config()
    trading = eff_settings.get("trading", {}) if isinstance(eff_settings.get("trading"), Mapping) else {}
    edge_cfg = trading.get("edge_strategy", {}) if isinstance(trading.get("edge_strategy"), Mapping) else {}
    raw_ids = edge_cfg.get("custom_strategy_ids") or []
    if not isinstance(raw_ids, list) or not raw_ids:
        return []

    active_prof = str(trading.get("strategy_profile") or "").strip().lower()
    custom_profiles = load_custom_profiles()
    cert_hashes: dict[str, str] = {}
    if active_prof in custom_profiles:
        cert_hashes = dict(custom_profiles[active_prof].statistical_certification.strategy_code_hashes)

    store = resolve_port("service_benchmark_store", ServiceBenchmarkStorePort)
    registered: list[str] = []
    for raw_sid in raw_ids:
        sid = str(raw_sid or "").strip()
        if not sid:
            continue
        row = await store.get_custom_strategy(sid)
        if not isinstance(row, Mapping):
            continue
        spec_dict = dict(row)
        spec_dict.setdefault("strategy_id", sid)
        if sid in cert_hashes:
            spec_dict["certified_code_hash"] = cert_hashes[sid]
        sym = str(spec_dict.get("symbol") or "").strip().upper()
        cls_attrs: dict[str, Any] = {
            "strategy_id": sid,
            "_custom_spec": spec_dict,
            "timeframe": str(spec_dict.get("timeframe") or "H1").strip().upper(),
            "applicable_symbols": {sym} if sym else set(),
        }
        adapter_cls = type(f"CustomAdapter_{sid}", (CustomEdgeStrategyAdapter,), cls_attrs)
        StrategyRegistry.register(adapter_cls, overwrite=True)
        registered.append(sid)
    return registered
