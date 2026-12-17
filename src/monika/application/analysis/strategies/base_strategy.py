import logging
import math
from abc import ABC, abstractmethod
from bisect import bisect_left, bisect_right
from dataclasses import dataclass, field
from collections.abc import Sequence
from datetime import datetime, timedelta, timezone
from enum import Enum
from typing import Any, Literal, Optional

logger = logging.getLogger(__name__)


import monika.core.primitives.clock as clock
from monika.domain.indicators.classic import compute_atr as _domain_compute_atr, compute_rsi as _domain_compute_rsi
from monika.domain.market.instrument_identity import is_equity_cfd_symbol

_TIMEFRAME_DELTAS: dict[str, timedelta] = {
    "M1": timedelta(minutes=1),
    "M5": timedelta(minutes=5),
    "M15": timedelta(minutes=15),
    "M30": timedelta(minutes=30),
    "H1": timedelta(hours=1),
    "H4": timedelta(hours=4),
    "D1": timedelta(days=1),
    "W1": timedelta(weeks=1),
}


class StrategyTier(str, Enum):
    VALIDATED = "validated"  # Empirically verified, positive DSR/PF, zero ruin risk, allowed to trade live/paper
    EXPERIMENTAL = "experimental"  # In discovery or incubation, paper-shadow only, cannot place live trades
    QUARANTINED = "quarantined"  # Negative edge, high drawdown, structural flaw, or decaying: suppressed from execution


QUARANTINED_STRATEGY_IDS: set[str] = {
    "smc_fvg",
    "btc_donchian_breakout",
    "donchian_breakout",
    "bollinger_reversion",
    "asian_range_fade",
    "xti_pairs_readiness",
    "gbpusd_trend_breakout",
    "xauusd_atr_exhaustion",
    "xau_trend_engine",
    "alpha_xtiusd_374fa7",
    "alpha_eurusd_8060ed",
    "alpha_xauusd_5044bf",
    "alpha_xauusd_7358c1",
    "alpha_xauusd_a84e8d",
    "alpha_xtiusd_83031c",
}

# Deprecated compatibility symbol. Strategy promotion is decided exclusively by the
# evidence store (see StrategyRegistry.get_tier); this set must stay empty.
PROMOTED_EMPIRICAL_STRATEGIES: set[str] = set()


class CandleDict(dict):
    """Dictionary supporting both item lookup (c['high']) and attribute access (c.high)."""

    def __getattr__(self, name: str) -> Any:
        try:
            return self[name]
        except KeyError as exc:
            raise AttributeError(f"'CandleDict' object has no attribute '{name}'") from exc

    def __setattr__(self, name: str, value: Any) -> None:
        self[name] = value


@dataclass
class EdgeSignal:
    strategy_id: str
    symbol: str
    direction: Optional[str]  # 'buy' | 'sell' | None
    valid: bool
    confidence: float  # 0-1, strategy-native conviction
    entry_price: Optional[float] = None
    stop_loss: Optional[float] = None
    take_profit: Optional[float] = None
    max_hold_minutes: Optional[int] = None
    ttl_minutes: Optional[int] = None  # Alpha Time-to-Live / half-life before signal expires
    factor_family: str = "trend"  # 'trend' | 'mean_reversion' | 'stat_arb' | 'breakout'
    force_session_close: bool = False
    exit_style: str = "intraday_adr"  # 'intraday_adr' or 'trend_trailing'
    rationale: str = ""
    tags: list[str] = field(default_factory=list)  # e.g. "mean_reversion" | "trend"
    meta: dict = field(default_factory=dict)
    paired_leg: Optional["EdgeSignal"] = None  # Hedge leg for stat-arb pairs
    timeframe: Optional[str] = None
    cooldown_seconds: Optional[float] = None

    def is_executable(self, min_rr: float = 1.0) -> bool:
        """Validate physical geometry and completeness of executable trading signal."""
        if not self.valid or self.direction not in ("buy", "sell"):
            return False
        if math.isnan(self.confidence) or self.confidence <= 0.0:
            return False
        if self.entry_price is None or self.entry_price <= 0:
            return False
        if self.stop_loss is None or self.stop_loss <= 0:
            return False
        if self.take_profit is None or self.take_profit <= 0:
            return False

        if self.direction == "buy":
            if not (self.stop_loss < self.entry_price < self.take_profit):
                return False
            risk = self.entry_price - self.stop_loss
            reward = self.take_profit - self.entry_price
        else:
            if not (self.take_profit < self.entry_price < self.stop_loss):
                return False
            risk = self.stop_loss - self.entry_price
            reward = self.entry_price - self.take_profit

        # Fail closed on sub-pip infinitesimal risk (< 1e-4) or insufficient risk-reward ratio
        if risk < 1e-4 or (reward / risk) < min_rr:
            return False

        # Validate hedge leg recursively for pairs/stat-arb strategies
        if self.paired_leg is not None and not self.paired_leg.is_executable(min_rr=min_rr):
            return False

        return True


class EdgeStrategy(ABC):
    strategy_id: str = ""
    applicable_symbols: set[str] = set()
    compatible_regimes: set[str] = {"ALL"}  # Set of supported market regimes, e.g. {"TREND", "STRONG_TREND"}
    factor_family: str = "trend"  # Factor family for portfolio risk parity
    min_sample_size: int = 30

    def __init__(self, settings: Optional[dict] = None, *args, **kwargs):
        self.settings = settings or {}
        strat_id = getattr(self, "strategy_id", "")
        self.cfg = self.resolve_strategy_cfg(self.settings, strat_id)

    def param(self, key: str, default: Any = None) -> Any:
        """Read a strategy-specific parameter from resolved `self.cfg` (SSoT)."""
        if isinstance(self.cfg, dict) and key in self.cfg:
            return self.cfg[key]
        return default

    @staticmethod
    def resolve_strategy_cfg(settings: Optional[dict], strategy_id: str) -> dict[str, Any]:
        """Resolve per-strategy config supporting both edge_strategy.strategies.<id> and legacy edge_strategy.<id>."""
        from monika.core.config.settings import get_edge_strategy_config

        return get_edge_strategy_config(settings, strategy_id)

    @staticmethod
    def parse_candle_utc(ts_raw: Any) -> Optional[datetime]:
        """Parse a candle timestamp (datetime or ISO string) into timezone-aware UTC."""
        if isinstance(ts_raw, datetime):
            return ts_raw.replace(tzinfo=timezone.utc) if ts_raw.tzinfo is None else ts_raw.astimezone(timezone.utc)
        if isinstance(ts_raw, str) and ts_raw:
            try:
                dt = datetime.fromisoformat(ts_raw.replace("Z", "+00:00"))
                return dt.replace(tzinfo=timezone.utc) if dt.tzinfo is None else dt.astimezone(timezone.utc)
            except ValueError:
                return None
        return None

    @staticmethod
    def compute_ema(closes: list[float], period: int) -> float:
        """Compute causal Exponential Moving Average on a close sequence."""
        if not closes:
            return 0.0
        alpha = 2.0 / (period + 1)
        val = float(closes[0])
        for price in closes[1:]:
            val = (float(price) * alpha) + (val * (1.0 - alpha))
        return val

    @staticmethod
    def compute_atr(candles: Sequence[Any], period: int = 14) -> float:
        """Compute simple ATR over the trailing `period` true ranges via domain indicator SSOT."""
        if period < 1 or len(candles) < period + 1:
            return 0.0
        highs = [float(c.high if hasattr(c, "high") else c["high"]) for c in candles]
        lows = [float(c.low if hasattr(c, "low") else c["low"]) for c in candles]
        closes = [float(c.close if hasattr(c, "close") else c["close"]) for c in candles]
        atr_series = _domain_compute_atr(highs, lows, closes, period=period, method="sma")
        val = float(atr_series.iloc[-1])
        return val if math.isfinite(val) else 0.0

    @staticmethod
    def compute_rsi(
        closes: Any,
        period: int = 14,
        *,
        method: Literal["wilder", "sma"] = "sma",
        min_bars: Optional[int] = None,
    ) -> float:
        """Compute causal scalar RSI (`sma` or `wilder`) via domain indicator SSOT."""
        required = (period + 1) if min_bars is None else min_bars
        if period < 1 or len(closes) < required:
            return 50.0
        rsi_series = _domain_compute_rsi(closes, period=period, method=method)
        val = float(rsi_series.iloc[-1])
        return val if math.isfinite(val) else 50.0

    @staticmethod
    def compute_rsi_series(
        closes: Any,
        period: int = 14,
        *,
        method: Literal["wilder", "sma"] = "wilder",
    ) -> list[float]:
        """Compute causal RSI series via domain indicator SSOT with neutral 50.0 warmup."""
        n = len(closes)
        if period < 1 or n < period + 1:
            return [50.0] * n
        rsi_series = _domain_compute_rsi(closes, period=period, method=method)
        return [50.0 if not math.isfinite(float(v)) else float(v) for v in rsi_series]

    def is_enabled(self, symbol: str) -> bool:
        if "enabled" in self.cfg:
            if not self.cfg.get("enabled", True):
                return False
        elif isinstance(self.settings, dict) and self.settings.get("trading", {}).get("decision_mode") == "ai_only":
            if self.strategy_id in (
                "connors_rsi2_equity",
                "asia_brk_metals",
                "metals_donchian_trend",
                "london_gold_breakout",
                "cta_d1_trend",
                "index_ibs_pullback",
                "crypto_donchian_h4",
                "equity_intraday_gap_fade",
            ):
                return False
        cfg_syms = self.cfg.get("applicable_symbols")
        if isinstance(cfg_syms, (list, tuple, set)) and cfg_syms:
            eff_syms = {str(s).strip().upper() for s in cfg_syms if s}
            return symbol.strip().upper() in eff_syms
        return not self.applicable_symbols or symbol in self.applicable_symbols

    def is_regime_compatible(self, regime: str) -> bool:
        """Evaluates whether this strategy is designed to operate under the given market regime."""
        if not self.compatible_regimes or "ALL" in self.compatible_regimes:
            return True
        norm_regime = str(regime or "").upper().replace(" ", "_")
        if norm_regime in self.compatible_regimes:
            return True

        # Normalized regime alias resolution covering all canonical and descriptive vocabularies
        _REGIME_ALIASES = {
            # Range / Mean Reverting / Consolidation family
            "RANGE": {
                "RANGE",
                "RANGING",
                "MEAN_REVERTING",
                "COMPRESSED",
                "SQUEEZE_CONSOLIDATION",
                "CHOP_RANGING",
                "RANGING_COMPRESSION",
            },
            "RANGING": {
                "RANGE",
                "RANGING",
                "MEAN_REVERTING",
                "COMPRESSED",
                "SQUEEZE_CONSOLIDATION",
                "CHOP_RANGING",
                "RANGING_COMPRESSION",
            },
            "MEAN_REVERTING": {"RANGE", "RANGING", "MEAN_REVERTING", "COMPRESSED", "SQUEEZE_CONSOLIDATION"},
            "COMPRESSED": {"RANGE", "RANGING", "COMPRESSED", "SQUEEZE_CONSOLIDATION"},
            "SQUEEZE_CONSOLIDATION": {"RANGE", "RANGING", "COMPRESSED", "SQUEEZE_CONSOLIDATION", "MEAN_REVERTING"},
            # Chop / Volatile Chop family
            "CHOP": {"CHOP", "CHOPPY", "VOLATILE_CHOP", "CHOP_RANGING"},
            "CHOPPY": {"CHOP", "CHOPPY", "VOLATILE_CHOP", "CHOP_RANGING"},
            "VOLATILE_CHOP": {"CHOP", "CHOPPY", "VOLATILE_CHOP", "CHOP_RANGING"},
            "CHOP_RANGING": {"CHOP", "CHOPPY", "VOLATILE_CHOP", "RANGE", "RANGING"},
            # Trend / Breakout expansion family
            "TREND": {"TREND", "TRENDING", "STRONG_TREND", "WEAK_TREND", "TRENDING_EXPANSION"},
            "TRENDING": {"TREND", "TRENDING", "STRONG_TREND", "WEAK_TREND", "TRENDING_EXPANSION"},
            "STRONG_TREND": {"STRONG_TREND", "TREND", "TRENDING", "EXPANDING_FAST", "BREAKOUT_EXPANSION"},
            "WEAK_TREND": {"WEAK_TREND", "TREND", "TRENDING"},
            "EXPANDING_FAST": {"EXPANDING_FAST", "BREAKOUT_EXPANSION", "STRONG_TREND", "TREND"},
            "BREAKOUT_EXPANSION": {"BREAKOUT_EXPANSION", "EXPANDING_FAST", "STRONG_TREND", "TREND"},
        }
        aliases = _REGIME_ALIASES.get(norm_regime, {norm_regime})
        return bool(aliases.intersection(self.compatible_regimes))

    @staticmethod
    def _current_bucket_start(ref_utc: datetime, norm_tf: str) -> datetime:
        utc_dt = ref_utc.replace(tzinfo=timezone.utc) if ref_utc.tzinfo is None else ref_utc.astimezone(timezone.utc)
        if norm_tf == "M1":
            return utc_dt.replace(second=0, microsecond=0)
        if norm_tf == "M5":
            return utc_dt.replace(minute=(utc_dt.minute // 5) * 5, second=0, microsecond=0)
        if norm_tf == "M15":
            return utc_dt.replace(minute=(utc_dt.minute // 15) * 15, second=0, microsecond=0)
        if norm_tf == "M30":
            return utc_dt.replace(minute=(utc_dt.minute // 30) * 30, second=0, microsecond=0)
        if norm_tf == "H1":
            return utc_dt.replace(minute=0, second=0, microsecond=0)
        if norm_tf == "H4":
            return utc_dt.replace(hour=(utc_dt.hour // 4) * 4, minute=0, second=0, microsecond=0)
        if norm_tf == "D1":
            return utc_dt.replace(hour=0, minute=0, second=0, microsecond=0)
        if norm_tf == "W1":
            return (utc_dt - timedelta(days=utc_dt.weekday())).replace(hour=0, minute=0, second=0, microsecond=0)
        return utc_dt.replace(second=0, microsecond=0)

    @staticmethod
    def _closed_before_cutoff(ref_utc: datetime, norm_tf: str, symbol: str = "") -> datetime:
        """Broker-offset-agnostic exclusive upper bound `ts < cutoff` for strictly closed bars.

        A continuous/intraday bar opened at `ts` is closed iff `ts + tf_delta <= ref_utc`,
        which eliminates UTC+2/UTC+3 broker forming-bar look-ahead on H4 and D1 candles.
        For US equity CFD D1 bars evaluated at NYSE open, falls back to UTC midnight so
        exchange-session filtering in ConnorsRsi2EquityStrategy remains DST-safe.
        """
        utc_dt = ref_utc.replace(tzinfo=timezone.utc) if ref_utc.tzinfo is None else ref_utc.astimezone(timezone.utc)
        if norm_tf == "D1" and symbol and is_equity_cfd_symbol(symbol):
            return EdgeStrategy._current_bucket_start(utc_dt, "D1")
        delta = _TIMEFRAME_DELTAS.get(norm_tf)
        if delta is not None:
            return utc_dt - delta + timedelta(microseconds=1)
        return EdgeStrategy._current_bucket_start(utc_dt, norm_tf)

    async def get_historical_candles(
        self,
        session: Any,
        symbol: str,
        timeframe: str = "H1",
        limit: int = 100,
        as_of: Optional[Any] = None,
        closed_only: bool = True,
    ) -> list[CandleDict]:
        """Built-in helper for quantitative strategies to retrieve historical OHLCV candles."""
        norm_tf = timeframe.upper()
        ref_utc = (EdgeStrategy.parse_candle_utc(as_of) if as_of is not None else None) or clock.now()
        cur_bucket = self._closed_before_cutoff(ref_utc, norm_tf, symbol) if closed_only else None

        def _filter_closed(raw_bars: list[Any]) -> list[CandleDict]:
            if cur_bucket is None:
                return [CandleDict(c) for c in raw_bars[-limit:]]
            out: list[CandleDict] = []
            for c in raw_bars:
                ts_val = c.get("timestamp") if isinstance(c, dict) else getattr(c, "timestamp", None)
                ts_utc = EdgeStrategy.parse_candle_utc(ts_val)
                if ts_utc is not None and ts_utc >= cur_bucket:
                    continue
                out.append(CandleDict(c))
            return out[-limit:]

        # Check in-memory Zero-Copy RingBuffer first (sub-microsecond latency, 0 DB roundtrips)
        if as_of is None:
            try:
                from monika.domain.market.candle_ring_buffer import RingBufferHub

                hub = RingBufferHub.get_instance()
                if hub.has_buffer(symbol, norm_tf):
                    hub_candles = hub.get_latest_candles(symbol, norm_tf, limit + (1 if closed_only else 0))
                    filtered_hub = _filter_closed(hub_candles)
                    if len(filtered_hub) >= min(limit, 20):
                        return filtered_hub
            except Exception as exc:
                logger.debug("RingBufferHub lookup failed for %s %s: %s", symbol, norm_tf, exc)

        from monika.domain.ports.analysis_repository import get_analysis_data_port

        cache_key = (symbol, norm_tf, str(as_of) if as_of is not None else None, bool(closed_only))

        # Check session-level in-memory cache to eliminate N+1 DB query storms
        if hasattr(session, "info") and isinstance(session.info, dict):
            candle_cache = session.info.setdefault("candle_cache", {})
            if cache_key in candle_cache:
                cached = candle_cache[cache_key]
                if cached and len(cached) >= limit:
                    return cached[-limit:]
            elif as_of is None and (symbol, norm_tf) in candle_cache:
                cached = _filter_closed(candle_cache[(symbol, norm_tf)])
                if cached and len(cached) >= limit:
                    return cached[-limit:]

            series_cache = session.info.get("candle_series_cache")
            if as_of is not None and isinstance(series_cache, dict) and (symbol, norm_tf) in series_cache:
                as_of_utc = EdgeStrategy.parse_candle_utc(as_of)
                if as_of_utc is not None:
                    ts_list, candles_tup = series_cache[(symbol, norm_tf)]
                    end_idx = (
                        bisect_left(ts_list, cur_bucket) if cur_bucket is not None else bisect_right(ts_list, as_of_utc)
                    )
                    return list(candles_tup[max(0, end_idx - limit) : end_idx])

        port = get_analysis_data_port(session)
        rows = (
            await port.get_ohlcv_bars(symbol, norm_tf, limit=limit, as_of=as_of, closed_before=cur_bucket)
            if port is not None
            else []
        )
        candles = [
            CandleDict(
                {
                    "timestamp": r["timestamp"].isoformat()
                    if hasattr(r["timestamp"], "isoformat")
                    else (str(r["timestamp"]) if r["timestamp"] else None),
                    "open": float(r["open"]),
                    "high": float(r["high"]),
                    "low": float(r["low"]),
                    "close": float(r["close"]),
                    "volume": float(r.get("volume") or 0.0),
                }
            )
            for r in rows
        ]
        if hasattr(session, "info") and isinstance(session.info, dict):
            session.info.setdefault("candle_cache", {})[cache_key] = candles

        return candles

    @staticmethod
    def derive_atr_brackets(
        entry_price: float,
        candles: list[CandleDict],
        direction: str,
        atr_period: int = 14,
        atr_multiplier_sl: float = 1.5,
        risk_reward_ratio: float = 1.5,
        symbol: Optional[str] = None,
    ) -> tuple[float, float]:
        """Compute robust ATR-based Stop Loss and Take Profit levels."""
        if entry_price <= 0:
            raise ValueError(f"Invalid non-positive entry_price: {entry_price}")
        if not candles or len(candles) < 2:
            raise ValueError(f"Insufficient candles ({len(candles) if candles else 0}) for ATR derivation")
        norm_dir = direction.lower()
        if norm_dir not in ("buy", "sell"):
            raise ValueError(f"Invalid direction: {direction}")
        if atr_multiplier_sl <= 0 or risk_reward_ratio <= 0:
            raise ValueError("atr_multiplier_sl and risk_reward_ratio must be strictly positive")

        tr_list = []
        for i in range(1, min(len(candles), atr_period + 1)):
            h = float(candles[-i].high)
            l = float(candles[-i].low)
            prev_c = float(candles[-i - 1].close)
            tr = max(h - l, abs(h - prev_c), abs(l - prev_c))
            tr_list.append(tr)
        atr = sum(tr_list) / len(tr_list) if tr_list else (entry_price * 0.005)
        if atr <= 0:
            atr = entry_price * 0.005

        sl_dist = atr * atr_multiplier_sl
        tp_dist = sl_dist * risk_reward_ratio

        if norm_dir == "buy":
            sl = entry_price - sl_dist
            tp = entry_price + tp_dist
        else:
            sl = entry_price + sl_dist
            tp = entry_price - tp_dist

        if sl <= 0 or tp <= 0:
            raise ValueError(f"Calculated bracket non-positive: sl={sl}, tp={tp}")

        digits = 5
        if symbol:
            from monika.domain.market.instrument_identity import resolve_instrument_identity

            digits = int(resolve_instrument_identity(symbol).digits)
        return round(sl, digits), round(tp, digits)

    @classmethod
    def build_bracket(
        cls,
        entry_price: float,
        direction: str,
        atr: float,
        atr_multiplier_sl: float = 1.5,
        risk_reward_ratio: float = 1.8,
        symbol: Optional[str] = None,
    ) -> tuple[float, float]:
        """Compute robust, geometrically sound Stop Loss and Take Profit levels using InstrumentIdentity digits."""
        if not (math.isfinite(entry_price) and math.isfinite(atr)) or entry_price <= 0 or atr <= 0:
            raise ValueError(f"Invalid entry ({entry_price}) or ATR ({atr}) for bracket calculation")
        if atr_multiplier_sl <= 0 or risk_reward_ratio <= 0:
            raise ValueError("atr_multiplier_sl and risk_reward_ratio must be strictly positive")

        sl_dist = atr * atr_multiplier_sl
        tp_dist = sl_dist * risk_reward_ratio

        norm_dir = direction.lower()
        if norm_dir == "buy":
            sl = entry_price - sl_dist
            tp = entry_price + tp_dist
        elif norm_dir == "sell":
            sl = entry_price + sl_dist
            tp = entry_price - tp_dist
        else:
            raise ValueError(f"Invalid direction: {direction}")

        if not (math.isfinite(sl) and math.isfinite(tp)) or sl <= 0 or tp <= 0:
            raise ValueError(f"Calculated bracket non-positive: sl={sl}, tp={tp}")

        digits = 5
        if symbol:
            from monika.domain.market.instrument_identity import resolve_instrument_identity

            digits = int(resolve_instrument_identity(symbol).digits)
        return round(sl, digits), round(tp, digits)

    @abstractmethod
    async def evaluate(
        self,
        session: Any,
        symbol: str,
        settings: dict,
        as_of: Optional[datetime] = None,
    ) -> Optional[EdgeSignal]: ...
