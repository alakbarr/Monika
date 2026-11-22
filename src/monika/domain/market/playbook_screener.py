"""
Deterministic Playbook Signal Screener Engine.

Evaluates multi-asset empirical trading playbooks against active price bars,
technical indicators, and session timings in pure Python.
Operates deterministically (<1ms) to eliminate LLM arithmetic hallucinations
and provide grounded quantitative confluence signals to Stage 2 analysis.
"""

from __future__ import annotations

import logging
import math
import re
from dataclasses import dataclass, field
from datetime import datetime, timezone
from pathlib import Path
from typing import Any, Callable, Dict, List, Optional, Protocol, Set, Tuple

import pandas as pd

from monika.core.primitives.bounded_lru_cache import BoundedLRUCache
from monika.domain.indicators.classic import (
    compute_atr as canonical_compute_atr,
    compute_bollinger_bands as canonical_compute_bollinger_bands,
    compute_donchian_channels as canonical_compute_donchian_channels,
    compute_moving_averages as canonical_compute_moving_averages,
    compute_rsi as canonical_compute_rsi,
    compute_stochastic as canonical_compute_stochastic,
    compute_supertrend as canonical_compute_supertrend,
)

logger = logging.getLogger(__name__)


@dataclass
class PlaybookSpec:
    """Formal specification of an empirical trading playbook."""

    name: str
    symbol: str
    regime: str
    timeframe: str
    min_rr: float
    profit_factor: float
    win_rate: float
    sharpe_ratio: float
    max_drawdown_pct: float
    sl_atr_mult: float = 1.5
    tp_atr_mult: float = 3.0
    max_hold_bars: int = 24
    description: str = ""
    status: str = "active"
    file_path: Optional[Path] = None
    legacy_unvalidated: bool = False
    legacy_t_statistic: Optional[float] = None


@dataclass
class PlaybookTriggerSignal:
    """Deterministic trade signal emitted by an empirical playbook."""

    playbook_name: str
    symbol: str
    direction: str  # "BUY" or "SELL"
    entry_price: float
    sl_price: float
    tp_price: float
    sl_distance: float
    tp_distance: float
    rr_ratio: float
    max_hold_bars: int
    historical_pf: float
    historical_win_rate: float
    historical_sharpe: float
    historical_max_dd: float
    trigger_reasons: List[str]
    macro_alignment: str = "NEUTRAL"  # "ALIGNED", "NEUTRAL", or "OPPOSED"
    confidence: float = 0.75
    legacy_unvalidated: bool = False


@dataclass
class PlaybookScreeningReport:
    """Structured report returned by the Playbook Screener."""

    symbol: str
    evaluated_at: datetime
    active_signals: List[PlaybookTriggerSignal] = field(default_factory=list)
    monitoring_playbooks: List[Dict[str, str]] = field(default_factory=list)
    cooldown_playbooks: List[str] = field(default_factory=list)
    total_evaluated: int = 0
    legacy_unvalidated_count: int = 0

    def format_for_prompt(self) -> str:
        """Format screening result as a concise, high-confluence prompt card for LLM."""
        lines = [
            f"-- QUANTITATIVE PLAYBOOK SIGNAL SCREENER ({self.symbol}) --",
            f"Evaluated: {self.total_evaluated} Empirical Playbooks | UTC Time: {self.evaluated_at.strftime('%Y-%m-%d %H:%M UTC')}",
            "",
        ]
        if self.legacy_unvalidated_count > 0:
            lines.append(
                f"[LEGACY UNVALIDATED STATISTICAL PRIOR] {self.legacy_unvalidated_count}/{self.total_evaluated} "
                "catalog playbooks carry unvalidated in-sample priors (do NOT treat historical PF/WR as live certainty)."
            )
            lines.append("")

        if self.cooldown_playbooks:
            lines.append(f"[COOLDOWN / CIRCUIT-BREAKER] {', '.join(self.cooldown_playbooks)}")
            lines.append("  (Temporarily suppressed due to 3 consecutive losses; undergoing 48h revalidation)")
            lines.append("")

        if self.active_signals:
            for sig in self.active_signals:
                lines.append(f"[TRIGGERED: {sig.playbook_name.upper()}]")
                lines.append(
                    f"  * Direction: {sig.direction} | Macro Alignment: {sig.macro_alignment} | Confidence: {sig.confidence:.2f}"
                )
                sharpe_label = (
                    f"Sharpe {sig.historical_sharpe:.2f}"
                    if sig.historical_sharpe > 0.0 and not sig.legacy_unvalidated
                    else "Sharpe N/A (legacy in-sample prior)"
                )
                lines.append(
                    f"  * Empirical Prior: PF {sig.historical_pf:.2f} | WinRate {sig.historical_win_rate:.1%} | "
                    f"{sharpe_label} | Max DD {sig.historical_max_dd:.1f}%"
                )
                if sig.legacy_unvalidated:
                    lines.append(
                        "  * [LEGACY UNVALIDATED STATISTICAL PRIOR] Historical in-sample stats ONLY (not walk-forward / "
                        "live-validated); require independent current SMC & RiskGate confirmation."
                    )
                lines.append("  * Trigger Conditions Met:")
                for r in sig.trigger_reasons:
                    lines.append(f"    - {r}")
                lines.append("  * Calibrated Order Invariants:")
                lines.append(f"    - Entry: {sig.entry_price}")
                lines.append(f"    - Stop-Loss: {sig.sl_price} (Buffer: {sig.sl_distance:.4f} pts)")
                lines.append(f"    - Take-Profit: {sig.tp_price} (Target: {sig.tp_distance:.4f} pts)")
                lines.append(f"    - Contractual R:R: 1:{sig.rr_ratio:.2f} | Max Hold: {sig.max_hold_bars} H1 bars")
                lines.append(
                    f"  * ACTION DIRECTIVE: If validated by SMC/Orderflow, submit with playbook_id: '{sig.playbook_name}'."
                )
                lines.append("")
        else:
            lines.append(
                f"[INACTIVE] All {self.total_evaluated} empirical playbooks currently inactive (conditions or session window unmet)."
            )
            lines.append("  Directive: Proceed with universal SMC/ICT structure or submit WAIT if no confluence.")
            lines.append("")

        if self.monitoring_playbooks:
            lines.append("-- NEARBY PLAYBOOKS IN MONITORING --")
            for mon in self.monitoring_playbooks[:3]:
                lines.append(f"  * {mon.get('name', 'Unknown')}: {mon.get('status', 'Monitoring')}")
            lines.append("")

        lines.append("-- END PLAYBOOK SCREENER --")
        return "\n".join(lines)


class PlaybookRepositoryProtocol(Protocol):
    """Protocol for empirical playbook persistence and catalog loading."""

    def get_playbooks_dir(self) -> Path: ...
    def set_playbooks_dir(self, custom_dir: Path) -> None: ...
    def load_playbooks_for_symbol(self, symbol: str) -> List[PlaybookSpec]: ...
    def load_reserve_playbooks(self, symbol: Optional[str] = None) -> List[Dict[str, Any]]: ...
    def parse_playbook_file(self, path: Path, expected_symbol: str) -> Optional[PlaybookSpec]: ...


_DEFAULT_PLAYBOOK_REPO_FACTORY: Optional[Callable[[], PlaybookRepositoryProtocol]] = None


class PlaybookRegistry:
    """In-memory registry and resolver for empirical playbook specifications."""

    _cached_specs: BoundedLRUCache[str, List[PlaybookSpec]] = BoundedLRUCache(maxsize=200, default_ttl_seconds=3600.0)
    _repository: Optional[PlaybookRepositoryProtocol] = None

    @classmethod
    def register_default_repository_factory(cls, factory: Callable[[], PlaybookRepositoryProtocol]) -> None:
        """Register the default infrastructure repository factory."""
        global _DEFAULT_PLAYBOOK_REPO_FACTORY
        _DEFAULT_PLAYBOOK_REPO_FACTORY = factory

    @classmethod
    def set_repository(cls, repo: Optional[PlaybookRepositoryProtocol]) -> None:
        """Set the active playbook repository adapter."""
        cls._repository = repo
        cls._cached_specs.clear()

    @classmethod
    def get_repository(cls) -> Optional[PlaybookRepositoryProtocol]:
        """Get the active repository from instance, registered factory, or domain port."""
        global _DEFAULT_PLAYBOOK_REPO_FACTORY
        if cls._repository is None:
            if _DEFAULT_PLAYBOOK_REPO_FACTORY is not None:
                cls._repository = _DEFAULT_PLAYBOOK_REPO_FACTORY()
            else:
                from monika.domain.ports import get_default_playbook_catalog_repository

                cls._repository = get_default_playbook_catalog_repository()
        return cls._repository

    @classmethod
    def register_specs(cls, symbol: str, specs: List[PlaybookSpec]) -> None:
        """Explicitly register in-memory specs for a symbol (testing/mocking)."""
        cls._cached_specs.put(symbol.strip().upper(), list(specs))

    @classmethod
    def clear_cache(cls) -> None:
        """Clear all cached playbook specifications."""
        cls._cached_specs.clear()

    @classmethod
    def get_playbooks_dir(cls) -> Path:
        """Resolve the playbooks directory path via repository."""
        repo = cls.get_repository()
        if repo is not None:
            return repo.get_playbooks_dir()
        raise RuntimeError("PlaybookCatalogPort repository not configured in domain port registry")

    @classmethod
    def set_playbooks_dir(cls, custom_dir: Path) -> None:
        """Explicitly override directory for testing via repository."""
        repo = cls.get_repository()
        if repo is not None:
            repo.set_playbooks_dir(custom_dir)
        cls._cached_specs.clear()

    @classmethod
    def load_playbooks_for_symbol(cls, symbol: str) -> List[PlaybookSpec]:
        """Load and cache all playbook specifications for a given symbol."""
        sym_clean = symbol.strip().upper()
        cached = cls._cached_specs.get(sym_clean)
        if cached is not None:
            return cached

        repo = cls.get_repository()
        if repo is not None:
            specs = repo.load_playbooks_for_symbol(sym_clean)
            cls._cached_specs.put(sym_clean, specs)
            return specs

        logger.warning(f"No PlaybookRepository configured; cannot load playbooks for {sym_clean}.")
        return []

    @classmethod
    def load_reserve_playbooks(cls, symbol: Optional[str] = None) -> List[Dict[str, Any]]:
        """Load quantitative reserve playbooks via repository."""
        repo = cls.get_repository()
        if repo is not None:
            return repo.load_reserve_playbooks(symbol)
        return []

    @classmethod
    def _parse_playbook_file(cls, path: Path, expected_symbol: str) -> Optional[PlaybookSpec]:
        """Delegate parsing to repository if available."""
        repo = cls.get_repository()
        if repo is not None:
            return repo.parse_playbook_file(path, expected_symbol)
        return None


class PlaybookScreener:
    """
    Deterministic quantitative signal screener.
    Screens active bars against symbol playbooks and computes calibrated orders.
    """

    @classmethod
    def compute_atr(cls, bars: List[Dict[str, Any]], period: int = 14) -> Optional[float]:
        """Compute Wilder's ATR using canonical domain indicators; returns None if missing or non-positive."""
        if not bars:
            return None
        if len(bars) < period + 1:
            ranges = [float(b.get("high", 0.0)) - float(b.get("low", 0.0)) for b in bars]
            val = float(sum(ranges) / len(ranges)) if ranges else 0.0
            return val if math.isfinite(val) and val > 0 else None

        highs = pd.Series([float(b.get("high", 0.0)) for b in bars], dtype=float)
        lows = pd.Series([float(b.get("low", 0.0)) for b in bars], dtype=float)
        closes = pd.Series([float(b.get("close", 0.0)) for b in bars], dtype=float)
        atr_series = canonical_compute_atr(highs, lows, closes, period=period)
        if not atr_series.empty:
            val = float(atr_series.iloc[-1])
            if math.isfinite(val) and val > 0:
                return val
        return None

    @classmethod
    def compute_ema(cls, values: List[float], period: int) -> float:
        """Compute Exponential Moving Average via canonical domain indicators."""
        if not values:
            return 0.0
        if len(values) < period:
            return float(sum(values) / len(values))
        ma_map = canonical_compute_moving_averages(
            pd.Series(values, dtype=float),
            sma_periods=(),
            ema_periods=(period,),
        )
        ema_series = ma_map.get(f"EMA_{period}")
        if ema_series is not None and not ema_series.empty:
            val = float(ema_series.iloc[-1])
            if math.isfinite(val):
                return val
        return float(sum(values) / len(values))

    @classmethod
    def compute_rsi(cls, closes: List[float], period: int = 14) -> float:
        """Compute Relative Strength Index via canonical domain indicators."""
        if len(closes) < period + 1:
            return 50.0
        rsi_series = canonical_compute_rsi(pd.Series(closes, dtype=float), period=period)
        if not rsi_series.empty:
            val = float(rsi_series.iloc[-1])
            if math.isfinite(val):
                return val
        return 50.0

    @classmethod
    def compute_stoch(
        cls,
        closes: List[float],
        highs: List[float],
        lows: List[float],
        k_period: int = 14,
        d_period: int = 3,
    ) -> Tuple[float, float]:
        """Compute Fast/Slow Stochastic Oscillator (%K, %D) via canonical domain indicators."""
        if len(closes) < k_period + d_period:
            return 50.0, 50.0
        k_series, d_series = canonical_compute_stochastic(
            pd.Series(highs, dtype=float),
            pd.Series(lows, dtype=float),
            pd.Series(closes, dtype=float),
            k_period=k_period,
            d_period=d_period,
        )
        if not k_series.empty and not d_series.empty:
            k_val = float(k_series.iloc[-1])
            d_val = float(d_series.iloc[-1])
            if math.isfinite(k_val) and math.isfinite(d_val):
                return k_val, d_val
        return 50.0, 50.0

    @classmethod
    def screen(
        cls,
        symbol: str,
        bars: List[Dict[str, Any]],
        indicators: Optional[Dict[str, Any]] = None,
        now_utc: Optional[datetime] = None,
        macro_regime: Optional[str] = None,
        cooldown_playbooks: Optional[Set[str]] = None,
        specs: Optional[List[PlaybookSpec]] = None,
    ) -> PlaybookScreeningReport:
        """
        Screen the latest bars for symbol against empirical playbooks.
        Fail closed: returns empty report if bars are insufficient or data is corrupt.
        """
        sym_clean = symbol.strip().upper()
        now = now_utc or datetime.now(timezone.utc)
        cooldowns = cooldown_playbooks or set()

        resolved_specs = list(specs) if specs is not None else PlaybookRegistry.load_playbooks_for_symbol(sym_clean)
        legacy_count = sum(1 for s in resolved_specs if getattr(s, "legacy_unvalidated", False))
        report = PlaybookScreeningReport(
            symbol=sym_clean,
            evaluated_at=now,
            total_evaluated=len(resolved_specs),
            legacy_unvalidated_count=legacy_count,
        )

        if len(bars) < 10:
            logger.debug(f"[{sym_clean}] Insufficient bars ({len(bars)}) for playbook screening.")
            return report

        # Extract bar arrays
        closes = [float(b.get("close", 0.0)) for b in bars]
        highs = [float(b.get("high", 0.0)) for b in bars]
        lows = [float(b.get("low", 0.0)) for b in bars]
        opens = [float(b.get("open", 0.0)) for b in bars]
        volumes = [float(b.get("tick_volume", b.get("volume", 0.0))) for b in bars]

        current_close = closes[-1]
        current_open = opens[-1]
        current_high = highs[-1]
        current_low = lows[-1]
        current_vol = volumes[-1]

        if current_close <= 0:
            return report

        # Fallback/Indicator values (fail closed if ATR unavailable or non-positive)
        ind_dict = indicators or {}
        raw_atr = ind_dict.get("atr_14")
        if raw_atr is None:
            raw_atr = ind_dict.get("atr")
        atr_val: Optional[float] = None
        if raw_atr is not None:
            try:
                cand_atr = float(raw_atr)
                if math.isfinite(cand_atr) and cand_atr > 0:
                    atr_val = cand_atr
            except TypeError, ValueError:
                atr_val = None
        if atr_val is None:
            atr_val = cls.compute_atr(bars, 14)
        if atr_val is None or not math.isfinite(atr_val) or atr_val <= 0:
            return report
        atr = atr_val

        rsi = float(ind_dict.get("rsi_14") or ind_dict.get("rsi") or cls.compute_rsi(closes, 14))
        ema9 = cls.compute_ema(closes, 9)
        ema20 = cls.compute_ema(closes, 20)
        ema21 = cls.compute_ema(closes, 21)
        ema34 = cls.compute_ema(closes, 34)
        ema40 = cls.compute_ema(closes, 40)
        ema50 = cls.compute_ema(closes, 50)
        ema200 = cls.compute_ema(closes, 200)
        avg_vol20 = sum(volumes[-20:]) / max(1.0, len(volumes[-20:])) if len(volumes) >= 5 else 1.0

        # Session & Bar Timing
        hour_utc = now.hour
        pre_london_bars = bars[-8:-1] if len(bars) >= 8 else bars[:-1]
        pre_london_high = max([float(b.get("high", 0.0)) for b in pre_london_bars]) if pre_london_bars else current_high
        pre_london_low = min([float(b.get("low", 0.0)) for b in pre_london_bars]) if pre_london_bars else current_low
        asian_range = pre_london_high - pre_london_low

        # Dynamic Donchian channel helper via canonical workspace indicator (anti-look-ahead slice [:-1])
        def _get_donchian(p_bars: int) -> Tuple[float, float]:
            p = max(2, min(p_bars, len(highs) - 1))
            if len(highs) >= p + 1:
                up_s, _mid_s, low_s = canonical_compute_donchian_channels(
                    pd.Series(highs[:-1], dtype=float),
                    pd.Series(lows[:-1], dtype=float),
                    pd.Series(closes[:-1], dtype=float),
                    window=p,
                )
                if not up_s.empty and not low_s.empty:
                    dh_val = float(up_s.iloc[-1])
                    dl_val = float(low_s.iloc[-1])
                    if math.isfinite(dh_val) and math.isfinite(dl_val):
                        return dh_val, dl_val
            h_win = highs[:-1]
            l_win = lows[:-1]
            return (max(h_win) if h_win else current_high), (min(l_win) if l_win else current_low)

        donchian_high20, donchian_low20 = _get_donchian(20)

        # 20-period standard deviation via canonical Bollinger Bands (1-sigma band width)
        std20 = max(atr, 1e-4)
        if len(closes) >= 20:
            upper_1s, mid_1s, _, _, _ = canonical_compute_bollinger_bands(
                pd.Series(closes, dtype=float),
                period=20,
                std_dev=1.0,
            )
            if not upper_1s.empty and not mid_1s.empty:
                cand_std = float(upper_1s.iloc[-1] - mid_1s.iloc[-1])
                if math.isfinite(cand_std) and cand_std > 0:
                    std20 = cand_std

        # Fast Stochastic (14, 3)
        stoch14_k, stoch14_d = cls.compute_stoch(closes, highs, lows, 14, 3)

        # Wick and Body characteristics for Rejection / Pinbar detection
        upper_wick = current_high - max(current_open, current_close)
        lower_wick = min(current_open, current_close) - current_low
        candle_body = abs(current_close - current_open)
        swing_high12 = max(highs[-13:-1]) if len(highs) >= 13 else current_high
        swing_low12 = min(lows[-13:-1]) if len(lows) >= 13 else current_low

        from monika.domain.risk.instruments.instruments import get_instrument_spec

        inst_spec = get_instrument_spec(sym_clean)
        prec = int(inst_spec.digits) if inst_spec is not None else 4

        for spec in resolved_specs:
            name_lower = spec.name.lower()
            if spec.name in cooldowns or name_lower in cooldowns:
                report.cooldown_playbooks.append(spec.name)
                continue

            signal: Optional[PlaybookTriggerSignal] = None

            # Archetype 1: London Open Volume Expansion Breakout
            if "london_expansion" in name_lower:
                if hour_utc in (7, 8, 9):
                    vol_ok = current_vol >= 1.05 * avg_vol20
                    if current_close > pre_london_high and current_close > current_open and vol_ok:
                        signal = cls._create_signal(
                            spec,
                            "BUY",
                            current_close,
                            atr,
                            prec,
                            [
                                f"Hour {hour_utc}:00 UTC aligns with European liquidity expansion window (07:00-09:00 UTC)",
                                f"H1 Close ({current_close:.{prec}f}) broke strictly above pre-London high ({pre_london_high:.{prec}f})",
                                f"Tick volume ({current_vol:.0f}) confirms volume expansion (>= 1.05x 20-MA {avg_vol20:.0f})",
                            ],
                            macro_regime,
                        )
                    elif current_close < pre_london_low and current_close < current_open and vol_ok:
                        signal = cls._create_signal(
                            spec,
                            "SELL",
                            current_close,
                            atr,
                            prec,
                            [
                                f"Hour {hour_utc}:00 UTC aligns with European liquidity expansion window (07:00-09:00 UTC)",
                                f"H1 Close ({current_close:.{prec}f}) broke strictly below pre-London low ({pre_london_low:.{prec}f})",
                                f"Tick volume ({current_vol:.0f}) confirms volume expansion (>= 1.05x 20-MA {avg_vol20:.0f})",
                            ],
                            macro_regime,
                        )
                else:
                    report.monitoring_playbooks.append(
                        {
                            "name": spec.name,
                            "status": f"Inactive outside London open window (Current: {hour_utc:02d}:00 UTC)",
                        }
                    )

            # Archetype 2: Asian Range Breakout
            elif "asian_range_breakout" in name_lower:
                if hour_utc in (7, 8):
                    if current_close > pre_london_high and current_close > ema50:
                        signal = cls._create_signal(
                            spec,
                            "BUY",
                            current_close,
                            atr,
                            prec,
                            [
                                f"Hour {hour_utc}:00 UTC Asian session breakout",
                                f"H1 Close ({current_close:.{prec}f}) broke above Asian range ({pre_london_high:.{prec}f})",
                                f"Trend alignment: Close > EMA50 ({ema50:.{prec}f})",
                            ],
                            macro_regime,
                        )
                    elif current_close < pre_london_low and current_close < ema50:
                        signal = cls._create_signal(
                            spec,
                            "SELL",
                            current_close,
                            atr,
                            prec,
                            [
                                f"Hour {hour_utc}:00 UTC Asian session breakdown",
                                f"H1 Close ({current_close:.{prec}f}) broke below Asian range ({pre_london_low:.{prec}f})",
                                f"Trend alignment: Close < EMA50 ({ema50:.{prec}f})",
                            ],
                            macro_regime,
                        )

            # Archetype 3: Tokyo / Asian Range Fade & Drift (Mean Reversion)
            elif (
                "tokyo_range_fade" in name_lower
                or "asian_range_fade" in name_lower
                or "tokyo_w" in name_lower
                or "asian_lunch_drift" in name_lower
            ):
                if hour_utc in (1, 2, 3, 4, 5, 6):
                    near_high = current_high >= pre_london_high - (0.2 * atr)
                    near_low = current_low <= pre_london_low + (0.2 * atr)
                    if near_high and current_close < current_open and rsi > 58:
                        signal = cls._create_signal(
                            spec,
                            "SELL",
                            current_close,
                            atr,
                            prec,
                            [
                                f"Tokyo/Asian Session ({hour_utc:02d}:00 UTC) range fade setup",
                                f"Tested upper boundary ({pre_london_high:.{prec}f}) with bearish rejection candle",
                                f"RSI exhausted ({rsi:.1f} > 58)",
                            ],
                            macro_regime,
                        )
                    elif near_low and current_close > current_open and rsi < 42:
                        signal = cls._create_signal(
                            spec,
                            "BUY",
                            current_close,
                            atr,
                            prec,
                            [
                                f"Tokyo/Asian Session ({hour_utc:02d}:00 UTC) range fade setup",
                                f"Tested lower boundary ({pre_london_low:.{prec}f}) with bullish rejection candle",
                                f"RSI oversold ({rsi:.1f} < 42)",
                            ],
                            macro_regime,
                        )

            # Archetype 4: New York Reversal / Morning Thrust
            elif "ny_reversal" in name_lower:
                if hour_utc in (13, 14, 15, 16):
                    prior_high = max(highs[-5:-1]) if len(highs) >= 5 else current_high
                    prior_low = min(lows[-5:-1]) if len(lows) >= 5 else current_low
                    if (
                        current_high >= prior_high
                        and current_close < current_open
                        and (current_high - current_close) > (current_close - current_low)
                    ):
                        signal = cls._create_signal(
                            spec,
                            "SELL",
                            current_close,
                            atr,
                            prec,
                            [
                                f"NY Session ({hour_utc:02d}:00 UTC) liquidity grab & reversal",
                                f"Swept liquidity above {prior_high:.{prec}f} with strong bearish rejection wick",
                            ],
                            macro_regime,
                        )
                    elif (
                        current_low <= prior_low
                        and current_close > current_open
                        and (current_close - current_low) > (current_high - current_close)
                    ):
                        signal = cls._create_signal(
                            spec,
                            "BUY",
                            current_close,
                            atr,
                            prec,
                            [
                                f"NY Session ({hour_utc:02d}:00 UTC) liquidity grab & reversal",
                                f"Swept liquidity below {prior_low:.{prec}f} with strong bullish rejection wick",
                            ],
                            macro_regime,
                        )

            # Archetype 5: London Fix Reversal
            elif "london_fix_reversal" in name_lower:
                if hour_utc in (15, 16, 17):
                    if rsi > 65 and current_close < current_open:
                        signal = cls._create_signal(
                            spec,
                            "SELL",
                            current_close,
                            atr,
                            prec,
                            [
                                f"London Fix ({hour_utc:02d}:00 UTC) rebalancing exhaustion",
                                f"RSI stretched ({rsi:.1f} > 65) with bearish closing momentum",
                            ],
                            macro_regime,
                        )
                    elif rsi < 35 and current_close > current_open:
                        signal = cls._create_signal(
                            spec,
                            "BUY",
                            current_close,
                            atr,
                            prec,
                            [
                                f"London Fix ({hour_utc:02d}:00 UTC) rebalancing exhaustion",
                                f"RSI oversold ({rsi:.1f} < 35) with bullish closing momentum",
                            ],
                            macro_regime,
                        )

            # Archetype 6: Donchian Channel Breakouts (Dynamic N-Period)
            elif "donchian" in name_lower or "dch_" in name_lower:
                m_dch = re.search(r"(?:dch|donchian)_(\d+)", name_lower)
                dch_period = int(m_dch.group(1)) if m_dch else 20
                dch_h, dch_l = _get_donchian(dch_period)
                if current_close > dch_h and current_close > current_open:
                    signal = cls._create_signal(
                        spec,
                        "BUY",
                        current_close,
                        atr,
                        prec,
                        [
                            f"{dch_period}-bar Donchian High Breakout ({dch_h:.{prec}f})",
                            f"Impulse close ({current_close:.{prec}f}) above {dch_period}-period highest high",
                        ],
                        macro_regime,
                    )
                elif current_close < dch_l and current_close < current_open:
                    signal = cls._create_signal(
                        spec,
                        "SELL",
                        current_close,
                        atr,
                        prec,
                        [
                            f"{dch_period}-bar Donchian Low Breakdown ({dch_l:.{prec}f})",
                            f"Impulse close ({current_close:.{prec}f}) below {dch_period}-period lowest low",
                        ],
                        macro_regime,
                    )

            # Archetype 7: EMA Bounces & Trend Retests (Dynamic Period P: 9, 20, 21, 34, 40, 50, 200)
            elif "ema" in name_lower and (
                "bounce" in name_lower
                or "retest" in name_lower
                or "touch" in name_lower
                or "cross" in name_lower
                or "ribbon" in name_lower
                or "pullback" in name_lower
            ):
                m_ema = re.search(r"ema(\d+)", name_lower)
                ema_p_num = int(m_ema.group(1)) if m_ema else 21
                if ema_p_num == 9:
                    ema_target = ema9
                elif ema_p_num == 20:
                    ema_target = ema20
                elif ema_p_num == 21:
                    ema_target = ema21
                elif ema_p_num == 34:
                    ema_target = ema34
                elif ema_p_num == 40:
                    ema_target = ema40
                elif ema_p_num == 50:
                    ema_target = ema50
                elif ema_p_num == 200:
                    ema_target = ema200
                else:
                    ema_target = cls.compute_ema(closes, ema_p_num)

                bullish_context = (ema9 > ema21) or (current_close > ema50)
                bearish_context = (ema9 < ema21) or (current_close < ema50)

                if bullish_context and current_low <= ema_target + (0.25 * atr) and current_close >= ema_target:
                    signal = cls._create_signal(
                        spec,
                        "BUY",
                        current_close,
                        atr,
                        prec,
                        [
                            f"EMA{ema_p_num} ({ema_target:.{prec}f}) dynamic trend support bounce",
                            f"Price held EMA{ema_p_num} buffer and closed bullish ({current_close:.{prec}f})",
                        ],
                        macro_regime,
                    )
                elif bearish_context and current_high >= ema_target - (0.25 * atr) and current_close <= ema_target:
                    signal = cls._create_signal(
                        spec,
                        "SELL",
                        current_close,
                        atr,
                        prec,
                        [
                            f"EMA{ema_p_num} ({ema_target:.{prec}f}) dynamic trend resistance rejection",
                            f"Price rejected EMA{ema_p_num} buffer and closed bearish ({current_close:.{prec}f})",
                        ],
                        macro_regime,
                    )

            # Archetype 8: Bollinger Band & Standard Deviation Fades (bb_15, bb_20, bb_25, dev10, dev13, etc.)
            elif "bollinger" in name_lower or "bb" in name_lower or "dev" in name_lower:
                m_bb = re.search(r"(?:bb_?|dev)(\d+)", name_lower)
                if m_bb:
                    raw_dev = int(m_bb.group(1))
                    bb_mult = raw_dev / 10.0 if raw_dev >= 10 else float(raw_dev)
                else:
                    bb_mult = 2.0

                upper_bb = ema21 + (bb_mult * std20)
                lower_bb = ema21 - (bb_mult * std20)

                if current_high >= upper_bb and current_close < upper_bb and current_close < current_open:
                    signal = cls._create_signal(
                        spec,
                        "SELL",
                        current_close,
                        atr,
                        prec,
                        [
                            f"Price pierced {bb_mult:.1f}-std Upper Band ({upper_bb:.{prec}f})",
                            f"Bearish mean-reversion candle closed back inside bands",
                        ],
                        macro_regime,
                    )
                elif current_low <= lower_bb and current_close > lower_bb and current_close > current_open:
                    signal = cls._create_signal(
                        spec,
                        "BUY",
                        current_close,
                        atr,
                        prec,
                        [
                            f"Price pierced {bb_mult:.1f}-std Lower Band ({lower_bb:.{prec}f})",
                            f"Bullish mean-reversion candle closed back inside bands",
                        ],
                        macro_regime,
                    )

            # Archetype 9: Stochastic Oscillator Crosses & Pullbacks (stoch8, stoch10, stoch14, stoch21)
            elif "stoch" in name_lower:
                m_st = re.search(r"stoch(\d+)", name_lower)
                k_per = int(m_st.group(1)) if m_st else 14
                k_val, d_val = (
                    (stoch14_k, stoch14_d) if k_per == 14 else cls.compute_stoch(closes, highs, lows, k_per, 3)
                )

                if k_val < 35 and k_val > d_val and current_close > current_open:
                    signal = cls._create_signal(
                        spec,
                        "BUY",
                        current_close,
                        atr,
                        prec,
                        [
                            f"Stochastic({k_per}) oversold bullish cross (%K={k_val:.1f} > %D={d_val:.1f})",
                            f"Bullish close confirming upward momentum",
                        ],
                        macro_regime,
                    )
                elif k_val > 65 and k_val < d_val and current_close < current_open:
                    signal = cls._create_signal(
                        spec,
                        "SELL",
                        current_close,
                        atr,
                        prec,
                        [
                            f"Stochastic({k_per}) overbought bearish cross (%K={k_val:.1f} < %D={d_val:.1f})",
                            f"Bearish close confirming downward momentum",
                        ],
                        macro_regime,
                    )
                elif "trend" in name_lower or "confluence" in name_lower:
                    if current_close > ema50 and k_val > d_val and k_val < 65 and current_close > current_open:
                        signal = cls._create_signal(
                            spec,
                            "BUY",
                            current_close,
                            atr,
                            prec,
                            [
                                f"Stochastic({k_per}) trend-pullback cross aligned > EMA50",
                                f"K={k_val:.1f} crossed above D={d_val:.1f}",
                            ],
                            macro_regime,
                        )
                    elif current_close < ema50 and k_val < d_val and k_val > 35 and current_close < current_open:
                        signal = cls._create_signal(
                            spec,
                            "SELL",
                            current_close,
                            atr,
                            prec,
                            [
                                f"Stochastic({k_per}) trend-pullback cross aligned < EMA50",
                                f"K={k_val:.1f} crossed below D={d_val:.1f}",
                            ],
                            macro_regime,
                        )

            # Archetype 10: Pinbar / Rejection Swings / Star Reversals / Sweep-Reenters
            elif (
                "pinbar" in name_lower
                or "rejection_swing" in name_lower
                or "star_reversal" in name_lower
                or "sweep_reenter" in name_lower
            ):
                if (
                    current_high >= swing_high12 - (0.15 * atr)
                    and upper_wick >= 1.6 * max(candle_body, 0.08 * atr)
                    and current_close < current_open
                ):
                    signal = cls._create_signal(
                        spec,
                        "SELL",
                        current_close,
                        atr,
                        prec,
                        [
                            f"Liquidity grab & rejection wick ({upper_wick:.{prec}f} >= 1.6x body) at swing high ({swing_high12:.{prec}f})",
                            f"Bearish confirmation close below open",
                        ],
                        macro_regime,
                    )
                elif (
                    current_low <= swing_low12 + (0.15 * atr)
                    and lower_wick >= 1.6 * max(candle_body, 0.08 * atr)
                    and current_close > current_open
                ):
                    signal = cls._create_signal(
                        spec,
                        "BUY",
                        current_close,
                        atr,
                        prec,
                        [
                            f"Liquidity grab & rejection wick ({lower_wick:.{prec}f} >= 1.6x body) at swing low ({swing_low12:.{prec}f})",
                            f"Bullish confirmation close above open",
                        ],
                        macro_regime,
                    )

            # Archetype 11: Consecutive Candle Exhaustion / Fade / Multi-Bar Reversals
            elif (
                "consec" in name_lower
                or "consecutive" in name_lower
                or "two_bar" in name_lower
                or "three_bar" in name_lower
            ):
                m_con = re.search(r"(\d+)bar", name_lower)
                consec_target = int(m_con.group(1)) if m_con else 3
                prior_bars = bars[-consec_target - 1 : -1] if len(bars) >= consec_target + 1 else []
                all_prior_bull = len(prior_bars) >= consec_target and all(
                    float(b.get("close", 0.0)) > float(b.get("open", 0.0)) for b in prior_bars
                )
                all_prior_bear = len(prior_bars) >= consec_target and all(
                    float(b.get("close", 0.0)) < float(b.get("open", 0.0)) for b in prior_bars
                )

                if all_prior_bull and current_close < current_open:
                    signal = cls._create_signal(
                        spec,
                        "SELL",
                        current_close,
                        atr,
                        prec,
                        [
                            f"{consec_target}-bar bullish streak exhaustion",
                            f"Reversal candle confirmed ({current_close:.{prec}f} < {current_open:.{prec}f})",
                        ],
                        macro_regime,
                    )
                elif all_prior_bear and current_close > current_open:
                    signal = cls._create_signal(
                        spec,
                        "BUY",
                        current_close,
                        atr,
                        prec,
                        [
                            f"{consec_target}-bar bearish streak exhaustion",
                            f"Reversal candle confirmed ({current_close:.{prec}f} > {current_open:.{prec}f})",
                        ],
                        macro_regime,
                    )

            # Archetype 12: Fair Value Gap (FVG) Retests & Mitigation
            elif "fvg" in name_lower:
                has_bull_fvg = len(bars) >= 4 and float(bars[-2].get("low", 0.0)) > float(bars[-4].get("high", 0.0))
                has_bear_fvg = len(bars) >= 4 and float(bars[-2].get("high", 0.0)) < float(bars[-4].get("low", 0.0))
                if has_bull_fvg and current_low <= float(bars[-2].get("low", 0.0)) and current_close > current_open:
                    signal = cls._create_signal(
                        spec,
                        "BUY",
                        current_close,
                        atr,
                        prec,
                        [
                            f"Bullish Fair Value Gap (FVG) retest & mitigation bounce",
                            f"H1 close ({current_close:.{prec}f}) confirmed institutional demand",
                        ],
                        macro_regime,
                    )
                elif has_bear_fvg and current_high >= float(bars[-2].get("high", 0.0)) and current_close < current_open:
                    signal = cls._create_signal(
                        spec,
                        "SELL",
                        current_close,
                        atr,
                        prec,
                        [
                            f"Bearish Fair Value Gap (FVG) retest & mitigation rejection",
                            f"H1 close ({current_close:.{prec}f}) confirmed institutional supply",
                        ],
                        macro_regime,
                    )

            # Archetype 13: Average Daily Range (ADR) Extreme Fade & Exhaustion
            elif "adr" in name_lower:
                day_high = max(highs[-14:]) if len(highs) >= 14 else current_high
                day_low = min(lows[-14:]) if len(lows) >= 14 else current_low
                day_span = day_high - day_low
                is_adr_exhausted = day_span >= 0.85 * (atr * 4.0)

                if (
                    is_adr_exhausted
                    and current_high >= day_high - (0.1 * atr)
                    and rsi >= 65
                    and current_close < current_open
                ):
                    signal = cls._create_signal(
                        spec,
                        "SELL",
                        current_close,
                        atr,
                        prec,
                        [
                            f"Intraday Range Exhaustion ({day_span:.{prec}f} >= 85% expected ADR)",
                            f"RSI overbought ({rsi:.1f}) with bearish reversal close",
                        ],
                        macro_regime,
                    )
                elif (
                    is_adr_exhausted
                    and current_low <= day_low + (0.1 * atr)
                    and rsi <= 35
                    and current_close > current_open
                ):
                    signal = cls._create_signal(
                        spec,
                        "BUY",
                        current_close,
                        atr,
                        prec,
                        [
                            f"Intraday Range Exhaustion ({day_span:.{prec}f} >= 85% expected ADR)",
                            f"RSI oversold ({rsi:.1f}) with bullish reversal close",
                        ],
                        macro_regime,
                    )

            # Archetype 14: Supertrend Trend Bounce (canonical Supertrend line & direction)
            elif "supertrend" in name_lower:
                st_series, st_dir_series = canonical_compute_supertrend(
                    pd.Series(highs, dtype=float),
                    pd.Series(lows, dtype=float),
                    pd.Series(closes, dtype=float),
                    period=10,
                    multiplier=3.0,
                )
                st_val = (
                    float(st_series.iloc[-1])
                    if not st_series.empty and math.isfinite(float(st_series.iloc[-1]))
                    else ema50
                )
                st_dir = (
                    int(st_dir_series.iloc[-1]) if not st_dir_series.empty else (1 if current_close > st_val else -1)
                )
                if (
                    st_dir >= 0
                    and current_close > st_val
                    and current_low <= st_val + (0.25 * atr)
                    and current_close > current_open
                ):
                    signal = cls._create_signal(
                        spec,
                        "BUY",
                        current_close,
                        atr,
                        prec,
                        [
                            f"Supertrend dynamic trendline support held ({st_val:.{prec}f})",
                            "Bullish continuation impulse close",
                        ],
                        macro_regime,
                    )
                elif (
                    st_dir <= 0
                    and current_close < st_val
                    and current_high >= st_val - (0.25 * atr)
                    and current_close < current_open
                ):
                    signal = cls._create_signal(
                        spec,
                        "SELL",
                        current_close,
                        atr,
                        prec,
                        [
                            f"Supertrend dynamic trendline resistance held ({st_val:.{prec}f})",
                            "Bearish continuation impulse close",
                        ],
                        macro_regime,
                    )

            # Archetype 15: RSI Extreme Reversal
            elif "rsi_extreme_reversal" in name_lower or "rsi_trend_pullback" in name_lower:
                if rsi >= 70 and current_close < current_open:
                    signal = cls._create_signal(
                        spec,
                        "SELL",
                        current_close,
                        atr,
                        prec,
                        [
                            f"RSI Overbought Extreme ({rsi:.1f} >= 70)",
                            f"Bearish confirmation close ({current_close:.{prec}f} < {current_open:.{prec}f})",
                        ],
                        macro_regime,
                    )
                elif rsi <= 30 and current_close > current_open:
                    signal = cls._create_signal(
                        spec,
                        "BUY",
                        current_close,
                        atr,
                        prec,
                        [
                            f"RSI Oversold Extreme ({rsi:.1f} <= 30)",
                            f"Bullish confirmation close ({current_close:.{prec}f} > {current_open:.{prec}f})",
                        ],
                        macro_regime,
                    )

            # Archetype 16: ATR Volatility Impulse
            elif "atr_impulse" in name_lower:
                bar_range = current_high - current_low
                if bar_range >= 1.5 * atr and current_vol >= 1.2 * avg_vol20:
                    if current_close > current_open and current_close > ema50:
                        signal = cls._create_signal(
                            spec,
                            "BUY",
                            current_close,
                            atr,
                            prec,
                            [
                                f"ATR Volatility Expansion bar ({bar_range:.{prec}f} >= 1.5x ATR {atr:.{prec}f})",
                                f"Volume surge ({current_vol:.0f} >= 1.2x avg {avg_vol20:.0f}) with trend alignment > EMA50",
                            ],
                            macro_regime,
                        )
                    elif current_close < current_open and current_close < ema50:
                        signal = cls._create_signal(
                            spec,
                            "SELL",
                            current_close,
                            atr,
                            prec,
                            [
                                f"ATR Volatility Expansion bar ({bar_range:.{prec}f} >= 1.5x ATR {atr:.{prec}f})",
                                f"Volume surge ({current_vol:.0f} >= 1.2x avg {avg_vol20:.0f}) with trend alignment < EMA50",
                            ],
                            macro_regime,
                        )

            # Archetype 17: General Trend / Breakout / Reversion Fallback Matching
            elif spec.regime == "breakout":
                if current_close > donchian_high20 and current_close > current_open:
                    signal = cls._create_signal(
                        spec,
                        "BUY",
                        current_close,
                        atr,
                        prec,
                        [f"Breakout regime match: New 20-bar high ({donchian_high20:.{prec}f})"],
                        macro_regime,
                    )
                elif current_close < donchian_low20 and current_close < current_open:
                    signal = cls._create_signal(
                        spec,
                        "SELL",
                        current_close,
                        atr,
                        prec,
                        [f"Breakout regime match: New 20-bar low ({donchian_low20:.{prec}f})"],
                        macro_regime,
                    )
            elif spec.regime == "trending":
                if current_close > ema50 and current_close > current_open and ema21 > ema50:
                    signal = cls._create_signal(
                        spec,
                        "BUY",
                        current_close,
                        atr,
                        prec,
                        [f"Trend regime alignment: Close ({current_close:.{prec}f}) > EMA50 and EMA21 > EMA50"],
                        macro_regime,
                    )
                elif current_close < ema50 and current_close < current_open and ema21 < ema50:
                    signal = cls._create_signal(
                        spec,
                        "SELL",
                        current_close,
                        atr,
                        prec,
                        [f"Trend regime alignment: Close ({current_close:.{prec}f}) < EMA50 and EMA21 < EMA50"],
                        macro_regime,
                    )
            elif spec.regime == "mean_reverting":
                if current_low <= donchian_low20 + (0.35 * atr) and current_close > current_open and rsi <= 42:
                    signal = cls._create_signal(
                        spec,
                        "BUY",
                        current_close,
                        atr,
                        prec,
                        [f"Mean-reverting support bounce: Low near 20-bar low, RSI oversold ({rsi:.1f} <= 42)"],
                        macro_regime,
                    )
                elif current_high >= donchian_high20 - (0.35 * atr) and current_close < current_open and rsi >= 58:
                    signal = cls._create_signal(
                        spec,
                        "SELL",
                        current_close,
                        atr,
                        prec,
                        [
                            f"Mean-reverting resistance rejection: High near 20-bar high, RSI overbought ({rsi:.1f} >= 58)"
                        ],
                        macro_regime,
                    )

            if signal is not None:
                report.active_signals.append(signal)

        # Sort active signals: ALIGNED macro first, then highest profit factor
        def _sort_key(s: PlaybookTriggerSignal) -> Tuple[int, float]:
            macro_score = 2 if s.macro_alignment == "ALIGNED" else (1 if s.macro_alignment == "NEUTRAL" else 0)
            return (macro_score, s.historical_pf)

        report.active_signals.sort(key=_sort_key, reverse=True)
        return report

    _MACRO_ALIGN_TABLE: Dict[str, Tuple[str, str]] = {
        "strong_dollar_expansion": ("OPPOSED", "ALIGNED"),
        "liquidity_contraction": ("OPPOSED", "ALIGNED"),
        "risk_on_expansion": ("ALIGNED", "OPPOSED"),
        "risk_on_bullish": ("ALIGNED", "OPPOSED"),
        "bullish": ("ALIGNED", "OPPOSED"),
        "risk_on": ("ALIGNED", "OPPOSED"),
        "weak_dollar": ("ALIGNED", "OPPOSED"),
        "expansion": ("ALIGNED", "OPPOSED"),
        "risk_off_bearish": ("OPPOSED", "ALIGNED"),
        "bearish": ("OPPOSED", "ALIGNED"),
        "risk_off": ("OPPOSED", "ALIGNED"),
        "strong_dollar": ("OPPOSED", "ALIGNED"),
        "contraction": ("OPPOSED", "ALIGNED"),
        "neutral": ("NEUTRAL", "NEUTRAL"),
        "unknown": ("NEUTRAL", "NEUTRAL"),
    }

    @classmethod
    def _create_signal(
        cls,
        spec: PlaybookSpec,
        direction: str,
        entry: float,
        atr: float,
        precision: int,
        reasons: List[str],
        macro_regime: Optional[str] = None,
    ) -> Optional[PlaybookTriggerSignal]:
        """Calculate calibrated SL, TP, and R:R parameters; fail closed on invalid ATR or levels."""
        if not math.isfinite(entry) or entry <= 0 or not math.isfinite(atr) or atr <= 0:
            return None

        sl_dist = max(atr * 0.5, spec.sl_atr_mult * atr)
        tp_dist = max(sl_dist * spec.min_rr, spec.tp_atr_mult * atr)

        if direction == "BUY":
            sl_price = round(entry - sl_dist, precision)
            tp_price = round(entry + tp_dist, precision)
            if sl_price <= 0 or sl_price >= entry or tp_price <= entry:
                return None
        else:
            sl_price = round(entry + sl_dist, precision)
            tp_price = round(entry - tp_dist, precision)
            if sl_price <= entry or tp_price <= 0 or tp_price >= entry:
                return None

        real_sl_dist = abs(entry - sl_price)
        real_tp_dist = abs(tp_price - entry)
        if real_sl_dist <= 0:
            return None
        rr = round(real_tp_dist / real_sl_dist, 2)

        # Exact Macro Alignment Evaluation (avoids 'strong_dollar_expansion' matching 'expansion')
        macro_align = "NEUTRAL"
        if macro_regime:
            m_key = str(macro_regime).strip().lower().replace("-", "_").replace(" ", "_")
            pair = cls._MACRO_ALIGN_TABLE.get(m_key)
            if pair is not None:
                macro_align = pair[0] if direction == "BUY" else pair[1]

        base_conf = 0.70 + min(0.20, (spec.profit_factor - 1.0) * 0.15)
        if macro_align == "ALIGNED":
            base_conf = min(0.95, base_conf + 0.10)
        elif macro_align == "OPPOSED":
            base_conf = max(0.40, base_conf - 0.15)

        return PlaybookTriggerSignal(
            playbook_name=spec.name,
            symbol=spec.symbol,
            direction=direction,
            entry_price=round(entry, precision),
            sl_price=sl_price,
            tp_price=tp_price,
            sl_distance=round(real_sl_dist, precision),
            tp_distance=round(real_tp_dist, precision),
            rr_ratio=rr,
            max_hold_bars=spec.max_hold_bars,
            historical_pf=spec.profit_factor,
            historical_win_rate=spec.win_rate,
            historical_sharpe=spec.sharpe_ratio,
            historical_max_dd=spec.max_drawdown_pct,
            trigger_reasons=reasons,
            macro_alignment=macro_align,
            confidence=round(base_conf, 2),
            legacy_unvalidated=spec.legacy_unvalidated,
        )
