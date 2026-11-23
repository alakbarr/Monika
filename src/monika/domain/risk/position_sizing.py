# ==============================================================================
# File: risk/position_sizing.py
# ==============================================================================

"""
Position Sizing Engine — Perhitungan lot berbasis risiko persentase (fixed-fractional).

Sesuai spesifikasi §9:
  - risk_amount = equity * (risk_percent_per_trade / 100)
  - sl_distance = abs(entry_price - stop_loss)
  - lot_size = risk_amount / (sl_distance * nilai_kontrak_per_lot)

Semua perhitungan bersifat deterministik (tanpa AI) dan disimpan di orders_log.
Menggunakan fallback tabel instrumen jika MT5 tidak aktif.
"""

import asyncio
import inspect
import logging
import math
from dataclasses import dataclass, field
from datetime import datetime, timedelta, timezone, UTC
from decimal import ROUND_FLOOR, ROUND_HALF_UP, Decimal
from typing import Any, Callable, Optional

import monika.core.primitives.clock as clock

from monika.core.config.risk_defaults import DEFAULT_VIX_THRESHOLDS
from monika.domain.market.direction import try_normalize_direction
from monika.domain.risk.position_math import round_lots_down

logger = logging.getLogger(__name__)


# ---------------------------------------------------------------------------
# Metadata Instrumen (Fallback statis — Nilai MT5 live jadi prioritas)
# Dipindahkan ke risk.domain.instruments untuk memutus siklus import
# ---------------------------------------------------------------------------

from monika.domain.risk.instruments.instruments import (  # noqa: F401 (re-exported)
    DEFAULT_GROUP_CAPS,
    DEFAULT_GROUP_MAP,
    DEFAULT_INSTRUMENTS,
    G10_USD_RATES,
    KNOWN_FX_CURRENCIES,
    InstrumentSpec,
    get_asset_group,
    get_instrument_spec,
    make_equity_cfd_spec,
    parse_broker_symbol_info,
)

# ---------------------------------------------------------------------------
# Result dataclass
# ---------------------------------------------------------------------------


@dataclass
class SizingResult:
    """Hasil perhitungan ukuran posisi (lot)."""

    symbol: str
    direction: str  # "buy" or "sell"
    entry_price: float
    stop_loss: float
    take_profit: float | None

    # Inputs
    account_equity: float
    risk_percent: float

    # Derived
    risk_amount_usd: float  # equity × risk_pct
    sl_distance_price: float  # |entry - sl|
    sl_distance_pips: float  # distance in pips
    pip_value_per_lot: float  # USD per pip per 1.0 lot
    raw_lots: float  # unrounded result
    recommended_lots: float  # rounded to lot_step, clamped to [min, max_lot]

    # Risk/reward
    rr_ratio: float | None  # take_profit distance / stop_loss distance

    # Status
    is_valid: bool  # False if any constraint violated
    rejection_reasons: list[str] = field(default_factory=list)

    # Metadata
    calculated_at: datetime = field(default_factory=clock.now)
    instrument_spec_source: str = "default"  # "mt5_live", "cache", or "default"
    metadata: dict[str, Any] = field(default_factory=dict)

    @property
    def sl_pips(self) -> float:
        """Alias untuk sl_distance_pips demi kompatibilitas logging & risk gate."""
        return self.sl_distance_pips

    def summary(self) -> str:
        status = "OK" if self.is_valid else f"REJECTED({', '.join(self.rejection_reasons)})"
        rr = f"{self.rr_ratio:.2f}" if self.rr_ratio else "N/A"
        return (
            f"{self.symbol} {self.direction.upper()} | "
            f"Lots={self.recommended_lots} | "
            f"Risk=${self.risk_amount_usd:.2f} ({self.risk_percent}%) | "
            f"SL={self.sl_distance_pips:.1f}pips | "
            f"RR=1:{rr} | {status}"
        )


# ---------------------------------------------------------------------------
# Calculator
# ---------------------------------------------------------------------------


class PositionSizer:
    """Menghitung rekomendasi ukuran lot berdasarkan parameter risiko dan equity."""

    def __init__(self, settings: dict | None = None, mt5_client=None, **kwargs):
        """
        Args:
        settings:   Full settings dict (uses trading.risk section).
        mt5_client: Optional live MT5Client for live symbol info.
        Falls back to DEFAULT_INSTRUMENTS if None or disconnected.
        """
        if settings is None:
            settings = kwargs.get("settings") or {}
        risk_cfg = kwargs.get("risk_cfg")
        if risk_cfg is None:
            risk_cfg = settings.get("trading", {}).get("risk", {}) or settings.get("risk", {})
        self._explicit_risk_cfg = kwargs.get("risk_cfg")
        self.settings = settings
        self.risk_percent: float = float(risk_cfg.get("risk_percent_per_trade", 1.0))
        self.min_rr: float = float(risk_cfg.get("min_rr_ratio", 1.5))
        self._mt5 = mt5_client or kwargs.get("client")

    def _risk_cfg(self) -> dict[str, Any]:
        if isinstance(self.settings, dict):
            cfg = self.settings.get("trading", {}).get("risk", {}) or self.settings.get("risk", {})
            if isinstance(cfg, dict) and cfg:
                return cfg
        return self._explicit_risk_cfg if isinstance(self._explicit_risk_cfg, dict) else {}

    def _current_risk_percent(self) -> float:
        cfg = self._risk_cfg()
        if "risk_percent_per_trade" in cfg and cfg["risk_percent_per_trade"] is not None:
            return float(cfg["risk_percent_per_trade"])
        return float(self.risk_percent)

    @staticmethod
    def _resolve_max_risk_cap(risk_cfg: dict[str, Any]) -> float:
        if not isinstance(risk_cfg, dict) or "max_risk_amount_usd" not in risk_cfg:
            return 1000.0
        raw = risk_cfg.get("max_risk_amount_usd")
        if raw is None:
            return float("inf")
        val = float(raw)
        return float("inf") if val <= 0.0 else val

    def _resolve_bounded_risk_percent(
        self,
        base_pct: float,
        risk_cfg: dict[str, Any],
        symbol: str,
        *,
        signal_mult: float | None = None,
        slot_decay_mult: float | None = None,
        enforce_ceiling: bool = False,
    ) -> tuple[float, float | None]:
        """Combine signal and slot-decay multipliers without double-compounding upside boosts."""
        eff_pct = float(base_pct)
        sig_m = max(0.0, float(signal_mult)) if signal_mult is not None else 1.0
        slot_m = max(0.0, float(slot_decay_mult)) if slot_decay_mult is not None else 1.0

        downside_factor = (sig_m if sig_m < 1.0 else 1.0) * (slot_m if slot_m < 1.0 else 1.0)
        upward_sig = sig_m if sig_m > 1.0 else 1.0
        upward_slot = slot_m if slot_m > 1.0 else 1.0

        if not enforce_ceiling:
            upside_factor = (
                upward_sig * upward_slot
                if (signal_mult is None or slot_decay_mult is None)
                else max(upward_sig, upward_slot)
            )
            return eff_pct * downside_factor * upside_factor, None

        raw_dyn_max = risk_cfg.get("dynamic_risk_max_pct") if isinstance(risk_cfg, dict) else None
        cfg_base = float(
            (risk_cfg.get("risk_percent_per_trade") if isinstance(risk_cfg, dict) else None)
            or self._current_risk_percent()
        )
        max_base_cap = float(raw_dyn_max) if raw_dyn_max is not None else cfg_base
        if isinstance(risk_cfg, dict) and not risk_cfg.get("dynamic_risk_scaling", True):
            max_base_cap = min(max_base_cap, cfg_base)

        from monika.domain.risk.portfolio_optimizer import get_asset_group

        is_metal = get_asset_group(symbol) == "METALS"
        metals_cfg_mult = (
            max(1.0, float(risk_cfg.get("metals_risk_multiplier", 1.0) or 1.0))
            if (is_metal and isinstance(risk_cfg, dict))
            else 1.0
        )

        if is_metal and upward_slot > 1.0:
            applied_metals = min(upward_slot, metals_cfg_mult)
            upside_factor = min(max(upward_sig, upward_slot), applied_metals)
            ceiling_pct = max_base_cap * applied_metals * downside_factor
        else:
            upside_factor = 1.0
            ceiling_pct = max_base_cap * downside_factor

        computed_pct = min(eff_pct * downside_factor * upside_factor, ceiling_pct)
        return computed_pct, ceiling_pct

    def _resolve_ai_risk_multiplier(
        self,
        *,
        risk_cfg: dict[str, Any],
        is_ai_discretionary: bool = False,
        source_strategy_id: str | None = None,
        decision_source: str | None = None,
    ) -> float:
        """Resolve clamped ai_risk_multiplier in hybrid mode for AI discretionary trades."""
        trading_cfg = self.settings.get("trading", {}) if isinstance(self.settings, dict) else {}
        decision_mode = (
            str(
                (trading_cfg.get("decision_mode") if isinstance(trading_cfg, dict) else None)
                or (self.settings.get("decision_mode") if isinstance(self.settings, dict) else None)
                or "ai"
            )
            .strip()
            .lower()
        )
        if decision_mode != "hybrid":
            return 1.0

        from monika.core.risk.quant_scorecard import is_ai_discretionary_source

        explicit_slot = source_strategy_id is not None or decision_source is not None
        is_ai = bool(is_ai_discretionary) or (
            explicit_slot and is_ai_discretionary_source(source_strategy_id, decision_source)
        )
        if not is_ai:
            return 1.0

        raw_mult = risk_cfg.get("ai_risk_multiplier", 1.0) if isinstance(risk_cfg, dict) else 1.0
        if raw_mult is None or isinstance(raw_mult, bool):
            return 1.0
        try:
            mult = float(raw_mult)
        except TypeError, ValueError:
            return 1.0
        if not math.isfinite(mult):
            return 1.0
        return max(0.1, min(1.5, mult))

    def update_settings(self, new_settings: dict[str, Any]) -> None:
        """Refresh runtime risk parameters when active strategy profile or YAML config changes."""
        if not isinstance(new_settings, dict):
            return
        self.settings = new_settings
        self._explicit_risk_cfg = None
        cfg = self._risk_cfg()
        if "risk_percent_per_trade" in cfg and cfg["risk_percent_per_trade"] is not None:
            self.risk_percent = float(cfg["risk_percent_per_trade"])
        if "min_rr_ratio" in cfg and cfg["min_rr_ratio"] is not None:
            self.min_rr = float(cfg["min_rr_ratio"])

    @classmethod
    def update_usdjpy_cache(cls, rate: float):
        cls._usdjpy_rate_cache = {"rate": rate, "ts": datetime.now(UTC)}

    async def _get_regime_size_multiplier(
        self, session, symbol: str, as_of: datetime | None = None, override_mult: float | None = None
    ) -> float:
        if override_mult is not None:
            return float(override_mult)
        try:
            from monika.domain.ports import get_default_regime_classifier

            classifier_fn: Callable[..., Any] | None = get_default_regime_classifier()
            if classifier_fn is not None and callable(classifier_fn):
                res: Any = classifier_fn(session, symbol, self.settings, as_of=as_of)
                regime = (await res) if inspect.isawaitable(res) else res
                if isinstance(regime, dict):
                    mult = float(regime.get("size_multiplier", 1.0))
                    if mult < 1.0:
                        logger.info(
                            f"[{symbol}] Regime-based size reduction: {mult:.2f}x "
                            f"(regime={regime.get('regime')}, quality={float(regime.get('composite_quality', 1.0)):.2f})"
                        )
                    return mult
            return 1.0
        except Exception as e:
            logger.debug(f"Regime classification failed for sizing, defaulting to 1.0: {e}")
            return 1.0

    async def calculate_with_session(
        self,
        session,
        symbol: str,
        direction: str,
        entry_price: float,
        stop_loss: float | None = None,
        take_profit: float | None = None,
        account_equity: float | None = None,
        risk_percent_override: float | None = None,
        vix_level: float | None = None,
        as_of: datetime | None = None,
        **kwargs,
    ) -> SizingResult:
        """Version baru dengan akses DB untuk pip value dinamis."""
        norm_dir = try_normalize_direction(direction)
        try:
            entry_price = float(entry_price)
        except TypeError, ValueError:
            entry_price = 0.0
        try:
            stop_loss = float(stop_loss) if stop_loss is not None else 0.0
        except TypeError, ValueError:
            stop_loss = 0.0
        if take_profit is not None:
            try:
                take_profit = float(take_profit)
            except TypeError, ValueError:
                take_profit = None

        if norm_dir is None:
            return self._invalid(
                symbol,
                str(direction or ""),
                entry_price,
                stop_loss,
                take_profit,
                float(account_equity) if account_equity is not None and math.isfinite(float(account_equity)) else 0.0,
                risk_percent_override if risk_percent_override is not None else self.risk_percent,
                [f"Invalid trade direction {direction!r} (fail-closed)"],
            )

        if account_equity is not None and (not math.isfinite(float(account_equity)) or float(account_equity) <= 0):
            return self._invalid(
                symbol,
                norm_dir,
                entry_price,
                stop_loss,
                take_profit,
                float(account_equity) if math.isfinite(float(account_equity)) else 0.0,
                risk_percent_override if risk_percent_override is not None else self.risk_percent,
                ["Account equity is zero, negative, or non-finite (blown account protection)"],
            )

        is_cent = False
        is_paper = True
        settings_dict = self.settings if isinstance(self.settings, dict) else {}
        if settings_dict:
            is_cent = bool(settings_dict.get("trading", {}).get("risk", {}).get("is_cent_account", False))
            pt_cfg = (
                settings_dict.get("trading", {}).get("paper_trading")
                if isinstance(settings_dict.get("trading"), dict)
                else None
            )
            if pt_cfg is not None:
                is_paper = bool(pt_cfg.get("enabled", True) if isinstance(pt_cfg, dict) else pt_cfg)
            elif "paper_trading" in settings_dict:
                root_pt = settings_dict.get("paper_trading")
                is_paper = bool(root_pt.get("enabled", True) if isinstance(root_pt, dict) else root_pt)
        if kwargs.get("is_paper") is not None:
            is_paper = bool(kwargs["is_paper"])

        direction = norm_dir
        is_backtest_run = bool(kwargs.get("is_backtest", False)) or (as_of is not None)
        live_used_margin: float = 0.0
        if self._mt5 is not None:
            try:
                async with asyncio.timeout(5.0):
                    info = await self._mt5.get_account_info()
                if info:
                    if info.get("is_cent_account"):
                        is_cent = True
                    raw_margin = info.get("margin")
                    if raw_margin is not None:
                        live_used_margin = float(raw_margin) / (100.0 if is_cent else 1.0)
                    if account_equity is None:
                        live_equity = float(info.get("normalized_equity") if is_cent else (info.get("equity") or 0.0))
                        if not math.isfinite(live_equity) or live_equity <= 0:
                            return self._invalid(
                                symbol,
                                norm_dir,
                                entry_price,
                                stop_loss,
                                take_profit,
                                live_equity if math.isfinite(live_equity) else 0.0,
                                risk_percent_override
                                if risk_percent_override is not None
                                else self._current_risk_percent(),
                                ["Live account equity is zero, negative, or non-finite (blown account protection)"],
                            )
                        account_equity = live_equity
            except Exception as e:
                logger.debug(f"Failed to fetch live account info for sizing: {e}")

        if account_equity is None or not math.isfinite(float(account_equity)) or float(account_equity) <= 0:
            if not is_paper and not is_backtest_run:
                return self._invalid(
                    symbol,
                    norm_dir,
                    entry_price,
                    stop_loss,
                    take_profit,
                    0.0,
                    risk_percent_override if risk_percent_override is not None else self._current_risk_percent(),
                    ["Live account equity unavailable from broker (fail-closed)"],
                )
            raw_bal = (
                (settings_dict.get("trading", {}).get("paper_trading", {}) or {}).get("initial_balance")
                if isinstance(settings_dict, dict) and isinstance(settings_dict.get("trading"), dict)
                else None
            )
            if raw_bal is None and isinstance(settings_dict, dict):
                raw_bal = (settings_dict.get("paper_trading") or {}).get("initial_balance")
            account_equity = float(raw_bal) if raw_bal is not None else 10000.0
        elif is_cent and account_equity > 1000 and kwargs.get("normalize_cent", True):
            account_equity = account_equity / 100.0

        raw_input_risk = risk_percent_override if risk_percent_override is not None else self._current_risk_percent()
        risk_cfg = self._risk_cfg()
        deterministic_quant = bool(kwargs.get("deterministic_quant", False))
        slot_decay_mult = kwargs.get("slot_decay_multiplier")
        signal_risk_mult = kwargs.get("signal_risk_multiplier")
        enforce_ceiling = bool(kwargs.get("enforce_risk_ceiling", False))

        risk_pct, risk_ceiling = self._resolve_bounded_risk_percent(
            raw_input_risk,
            risk_cfg,
            symbol,
            signal_mult=signal_risk_mult,
            slot_decay_mult=slot_decay_mult,
            enforce_ceiling=enforce_ceiling,
        )
        ai_mult = self._resolve_ai_risk_multiplier(
            risk_cfg=risk_cfg,
            is_ai_discretionary=bool(kwargs.get("is_ai_discretionary", False)),
            source_strategy_id=kwargs.get("source_strategy_id"),
            decision_source=kwargs.get("decision_source"),
        )
        if ai_mult != 1.0:
            risk_pct *= ai_mult
            if risk_ceiling is not None and ai_mult < 1.0:
                risk_ceiling *= ai_mult
        base_risk_pct = risk_pct

        streak_applied = False
        streak_scale_mult = 1.0

        if not deterministic_quant:
            # Apply VIX dynamic risk adjustment using settings thresholds
            vix_thresholds = risk_cfg.get("vix_thresholds", {})

            if risk_cfg.get("vix_risk_adjustment", True):
                normal = vix_thresholds.get("normal", 15)
                caution = vix_thresholds.get("caution", 20)
                defensive = vix_thresholds.get("defensive", 25)
                pause_thr = vix_thresholds.get("pause", 30)

                # If VIX is unavailable, treat as defensive
                effective_vix = vix_level if vix_level is not None else defensive

                if effective_vix < normal:
                    pass  # normal risk
                elif normal <= effective_vix < caution:
                    risk_pct *= 0.85
                elif caution <= effective_vix < defensive:
                    risk_pct *= 0.70
                elif defensive <= effective_vix < pause_thr:
                    risk_pct *= 0.50
                else:
                    risk_pct *= 0.25

            regime_multiplier = await self._get_regime_size_multiplier(session, symbol, as_of=as_of)
            if enforce_ceiling and not risk_cfg.get("dynamic_risk_scaling", True):
                regime_multiplier = min(regime_multiplier, 1.0)
            risk_pct = risk_pct * regime_multiplier

            if regime_multiplier < 1.0:
                logger.info(f"Regime-based size reduction for {symbol}: {regime_multiplier:.2f}x (ADX-based)")

            # TimesFM 3.0 Dispersion / Tail-Risk Sizing Adjustment
            try:
                from monika.domain.ports import (
                    get_default_risk_data_provider,
                    get_default_timesfm_alpha_calculator,
                )

                provider = get_default_risk_data_provider(session=session)
                tfm_fc = (
                    await provider.get_latest_timesfm_forecast(
                        symbol=symbol, timeframe="H1", max_age_hours=8.0, as_of=as_of, session=session
                    )
                    if provider
                    else None
                )
                if isinstance(tfm_fc, dict) and tfm_fc and not tfm_fc.get("is_fallback", False):
                    vol_ratio = float(tfm_fc.get("volatility_expansion_ratio", 1.0))
                    if math.isfinite(vol_ratio) and vol_ratio >= 1.40:
                        risk_pct *= 0.75
                        logger.info(
                            f"[{symbol}] TimesFM high dispersion tail-risk reduction applied: 0.75x (expansion_ratio={vol_ratio:.2f})"
                        )

                    # Quantile Asymmetry directional skew sizing multiplier
                    quantiles = tfm_fc.get("quantiles", {})
                    tfm_calc = get_default_timesfm_alpha_calculator()
                    if quantiles and tfm_calc is not None:
                        skew_alpha = tfm_calc.calculate_skew_from_quantiles(quantiles, current_price=entry_price)
                        skew_mult = tfm_calc.get_sizing_multiplier(skew_alpha, direction=direction)
                        if enforce_ceiling and not risk_cfg.get("dynamic_risk_scaling", True):
                            skew_mult = min(skew_mult, 1.0)
                        if skew_mult != 1.0:
                            risk_pct *= skew_mult
                            logger.info(
                                f"[{symbol}] TimesFM skew multiplier applied: {skew_mult:.2f}x "
                                f"(bias={skew_alpha.get('bias')}, skew={skew_alpha.get('skew_ratio')})"
                            )
            except Exception as tfm_err:
                logger.debug(f"[{symbol}] TimesFM sizing adjustment non-fatal: {tfm_err}")

            # EVT Fat-Tail Risk Sizing Multiplier (Peaks-Over-Threshold GPD)
            try:
                from monika.domain.ports import (
                    get_default_evt_tail_calculator,
                    get_default_risk_data_provider,
                )

                evt_calc_fn = get_default_evt_tail_calculator()
                risk_provider = get_default_risk_data_provider(session=session)
                if evt_calc_fn is not None and risk_provider is not None:
                    bars = await risk_provider.get_recent_price_bars(
                        symbol=symbol, timeframe="H1", limit=100, as_of=as_of, session=session
                    )
                    if bars and len(bars) >= 30:
                        import numpy as np

                        c_arr = np.array([float(b["close"]) for b in bars], dtype=float)
                        rets = np.diff(c_arr) / np.maximum(c_arr[:-1], 1e-8)
                        evt_res = evt_calc_fn(rets)
                        evt_mult = float(evt_res.get("risk_sizing_multiplier", 1.0))
                        if evt_mult < 1.0:
                            risk_pct *= evt_mult
                            logger.info(
                                f"[{symbol}] EVT fat-tail risk reduction applied: {evt_mult:.2f}x "
                                f"(regime={evt_res.get('tail_risk_regime')}, xi={evt_res.get('shape_xi')})"
                            )
            except Exception as evt_err:
                logger.debug(f"[{symbol}] EVT tail risk adjustment non-fatal: {evt_err}")

            # Streak Loss Mitigation (isolated strictly by active is_paper mode)
            try:
                paper_cfg = settings_dict.get("trading", {}).get("paper_trading", {})
                if not paper_cfg or not isinstance(paper_cfg, dict):
                    paper_cfg = (
                        settings_dict.get("paper_trading", {})
                        if isinstance(settings_dict.get("paper_trading"), dict)
                        else {}
                    )
                streak_policy = paper_cfg.get("streak_loss_policy", "warn_and_scale")
                if streak_policy == "warn_and_scale":
                    from monika.domain.ports import get_default_risk_data_provider

                    repo = get_default_risk_data_provider(session=session)
                    if repo is not None:
                        streak_count = await repo.get_loss_streak(is_paper=is_paper, as_of=as_of, session=session)
                        if streak_count >= 3:
                            scale_mult = float(paper_cfg.get("streak_risk_scale_factor", 0.5))
                            risk_pct *= scale_mult
                            streak_applied = True
                            streak_scale_mult = scale_mult
                            logger.info(
                                f"[{symbol}] Streak loss risk scaling applied: {scale_mult:.2f}x ({streak_count} consecutive losses)"
                            )
            except Exception as streak_err:
                logger.debug(f"[{symbol}] Streak loss sizing adjustment non-fatal: {streak_err}")

            # Turnover-Aware Churn Penalty (isolated strictly by active is_paper mode)
            try:
                from monika.domain.ports import get_default_risk_data_provider

                repo = get_default_risk_data_provider(session=session)
                if repo is not None:
                    recent_count = await repo.get_daily_trades_count(
                        symbol=symbol, is_paper=is_paper, as_of=as_of, session=session
                    )
                    if recent_count >= 3:
                        churn_mult = max(0.4, 1.0 / (1.0 + 0.15 * float(recent_count - 2)))
                        risk_pct *= churn_mult
                        logger.info(
                            f"[{symbol}] Turnover churn penalty applied: {churn_mult:.2f}x (recent 24h trades={recent_count})"
                        )
            except Exception as turn_err:
                logger.debug(f"[{symbol}] Turnover churn check non-fatal: {turn_err}")

            # Global Risk Multiplier Floor (bypassed cleanly by explicit deterministic slot_decay)
            min_multiplier_floor = float(risk_cfg.get("min_risk_multiplier_floor", 0.20))
            if base_risk_pct > 0 and (risk_pct / base_risk_pct) < min_multiplier_floor:
                clamped_risk = base_risk_pct * min_multiplier_floor
                logger.info(
                    f"[{symbol}] Combined risk multiplier ({risk_pct / base_risk_pct:.4f}x) "
                    f"clamped to global floor {min_multiplier_floor:.2f}x: {risk_pct:.3f}% -> {clamped_risk:.3f}%"
                )
                risk_pct = clamped_risk

            if risk_ceiling is not None and risk_pct > risk_ceiling:
                risk_pct = risk_ceiling

        spec = await self._get_instrument_spec_dynamic(session, symbol, as_of=as_of)
        if spec is None:
            return self._invalid(
                symbol,
                direction,
                entry_price,
                stop_loss,
                take_profit,
                account_equity,
                risk_pct,
                [f"Instrument specifications unavailable for {symbol}"],
            )

        mt5_margin_usd: float | None = None
        if self._mt5 is not None and hasattr(self._mt5, "calc_margin"):
            prelim = self._calculate_core(
                symbol=symbol,
                direction=direction,
                entry_price=entry_price,
                stop_loss=stop_loss,
                take_profit=take_profit,
                account_equity=account_equity,
                risk_pct=risk_pct,
                spec=spec,
                is_cent=is_cent,
                streak_applied=streak_applied,
                streak_scale_mult=streak_scale_mult,
                live_used_margin=live_used_margin,
                is_backtest_run=is_backtest_run,
                emit_log=False,
                **kwargs,
            )
            if prelim.is_valid and prelim.recommended_lots > 0:
                try:
                    async with asyncio.timeout(5.0):
                        m_info = await self._mt5.calc_margin(symbol, prelim.recommended_lots, direction, entry_price)
                    if isinstance(m_info, dict) and m_info.get("required_margin_usd") is not None:
                        m_val = float(m_info["required_margin_usd"])
                        if math.isfinite(m_val) and m_val >= 0:
                            mt5_margin_usd = m_val
                except Exception:
                    mt5_margin_usd = None

        return self._calculate_core(
            symbol=symbol,
            direction=direction,
            entry_price=entry_price,
            stop_loss=stop_loss,
            take_profit=take_profit,
            account_equity=account_equity,
            risk_pct=risk_pct,
            spec=spec,
            is_cent=is_cent,
            streak_applied=streak_applied,
            streak_scale_mult=streak_scale_mult,
            live_used_margin=live_used_margin,
            mt5_margin_usd=mt5_margin_usd,
            is_backtest_run=is_backtest_run,
            emit_log=True,
            **kwargs,
        )

    def _calculate_core(
        self,
        *,
        symbol: str,
        direction: str,
        entry_price: float,
        stop_loss: float,
        take_profit: float | None,
        account_equity: float,
        risk_pct: float,
        spec: InstrumentSpec,
        is_cent: bool = False,
        streak_applied: bool = False,
        streak_scale_mult: float = 1.0,
        live_used_margin: float = 0.0,
        mt5_margin_usd: float | None = None,
        is_backtest_run: bool = False,
        emit_log: bool = True,
        **kwargs,
    ) -> SizingResult:
        """Single canonical Decimal + fail-closed sizing engine shared by sync & async paths."""
        risk_cfg = self._risk_cfg()
        rejections: list[str] = []

        if not math.isfinite(risk_pct) or risk_pct <= 0:
            return self._invalid(
                symbol,
                direction,
                entry_price,
                stop_loss,
                take_profit,
                account_equity if math.isfinite(account_equity) else 0.0,
                risk_pct if math.isfinite(risk_pct) else 0.0,
                ["risk_pct must be strictly positive (> 0); non-positive risk / negative expectancy allocated"],
            )

        if not account_equity or not math.isfinite(account_equity) or account_equity <= 0:
            return self._invalid(
                symbol,
                direction,
                entry_price,
                stop_loss,
                take_profit,
                account_equity if math.isfinite(account_equity) else 0.0,
                risk_pct,
                ["account_equity must be positive and finite"],
            )

        if (
            not math.isfinite(entry_price)
            or not math.isfinite(stop_loss)
            or entry_price <= 0
            or stop_loss <= 0
            or (take_profit is not None and not math.isfinite(take_profit))
        ):
            return self._invalid(
                symbol,
                direction,
                entry_price if math.isfinite(entry_price) else 0.0,
                stop_loss if math.isfinite(stop_loss) else 0.0,
                take_profit if (take_profit is not None and math.isfinite(take_profit)) else None,
                account_equity,
                risk_pct,
                ["entry_price, stop_loss, or take_profit is zero, negative, or non-finite"],
            )

        norm_dir = try_normalize_direction(direction)
        if norm_dir is None:
            return self._invalid(
                symbol,
                str(direction or ""),
                entry_price,
                stop_loss,
                take_profit,
                account_equity,
                risk_pct,
                [f"Invalid trade direction {direction!r} (fail-closed)"],
            )
        direction = norm_dir

        if direction == "buy" and stop_loss >= entry_price:
            rejections.append("For BUY: stop_loss must be below entry_price")
        elif direction == "sell" and stop_loss <= entry_price:
            rejections.append("For SELL: stop_loss must be above entry_price")

        if take_profit is not None and take_profit > 0:
            if direction == "buy" and take_profit <= entry_price:
                rejections.append("For BUY: take_profit must be above entry_price")
            elif direction == "sell" and take_profit >= entry_price:
                rejections.append("For SELL: take_profit must be below entry_price")
        elif take_profit is not None and take_profit < 0:
            rejections.append("take_profit cannot be negative")

        vol_parity_cfg = risk_cfg.get("volatility_parity", {}) if isinstance(risk_cfg, dict) else {}
        raw_atr = kwargs.get("avg_atr") if "avg_atr" in kwargs else kwargs.get("atr")
        avg_atr: float | None = None
        if raw_atr is not None:
            try:
                atr_f = float(raw_atr)
            except TypeError, ValueError:
                atr_f = float("nan")
            if not math.isfinite(atr_f) or atr_f <= 0:
                rejections.append(f"Invalid ATR value {raw_atr!r} (must be finite > 0)")
            else:
                avg_atr = atr_f

        # 2. Calculate SL distance using Decimal fixed-point precision
        d_entry = Decimal(str(entry_price))
        d_sl = Decimal(str(stop_loss))
        d_pip_size = Decimal(str(spec.pip_size))
        d_digits = Decimal(10) ** -spec.digits

        d_sl_distance_price = abs(d_entry - d_sl).quantize(d_digits, rounding=ROUND_HALF_UP)
        sl_distance_price = float(d_sl_distance_price)
        if sl_distance_price < spec.pip_size:
            rejections.append(f"SL distance ({sl_distance_price}) is smaller than 1 pip ({spec.pip_size})")

        d_sl_distance_pips = d_sl_distance_price / d_pip_size if d_pip_size > 0 else Decimal("0")
        sl_distance_pips = float(d_sl_distance_pips)

        if spec.stops_level_pips > 0 and sl_distance_pips < spec.stops_level_pips:
            rejections.append(
                f"SL distance ({sl_distance_pips} pips) is smaller than broker minimum stops level ({spec.stops_level_pips} pips)"
            )

        # 3. Calculate raw risk amount
        d_equity = Decimal(str(account_equity))
        d_risk_pct = Decimal(str(risk_pct))
        d_risk_amount_usd = d_equity * (d_risk_pct / Decimal("100.0"))
        risk_amount_usd = float(d_risk_amount_usd)

        # 4. Calculate raw lot size
        d_pip_val = Decimal(str(spec.pip_value_per_lot))
        d_denom = d_sl_distance_pips * d_pip_val
        if spec.pip_value_per_lot <= 0 or sl_distance_pips <= 0 or d_denom <= 0:
            rejections.append("Cannot calculate lot size: pip_value or SL distance is zero")
            raw_lots = 0.0
        else:
            d_raw_lots = d_risk_amount_usd / d_denom
            raw_lots = float(d_raw_lots)

        # 5. Round DOWN to lot step
        recommended_lots = self._round_lots(raw_lots, spec.lot_step)
        max_risk_cap = self._resolve_max_risk_cap(risk_cfg)
        cent_risk_divisor = 100.0 if (is_cent and getattr(spec, "_source", "default") != "mt5_live") else 1.0

        if raw_lots > 0.0 and recommended_lots < spec.min_lot:
            min_lot_risk_usd = (spec.min_lot * sl_distance_pips * spec.pip_value_per_lot) / cent_risk_divisor
            if min_lot_risk_usd <= risk_amount_usd and min_lot_risk_usd <= max_risk_cap:
                recommended_lots = spec.min_lot
                logger.debug(
                    f"Lot size bumped from {raw_lots:.4f} to broker minimum {spec.min_lot} "
                    f"(risk ${min_lot_risk_usd:.2f} <= budget ${risk_amount_usd:.2f})"
                )
            else:
                rejections.append(
                    f"Calculated lot size ({raw_lots:.4f}) is below broker minimum ({spec.min_lot}), "
                    f"and broker minimum lot risk (${min_lot_risk_usd:.2f}) exceeds risk budget (${risk_amount_usd:.2f})"
                )
                recommended_lots = 0.0
        elif raw_lots <= 0.0:
            recommended_lots = 0.0
            rejections.append("Calculated lot size is zero or non-positive")

        if streak_applied and raw_lots < spec.min_lot:
            rejections.append(
                f"Loss streak scaling reduced lot size ({raw_lots:.4f}) below broker minimum lot ({spec.min_lot}); "
                f"trade rejected to preserve capital"
            )
            recommended_lots = 0.0
        elif len(rejections) == 0 and recommended_lots > 0.0:
            recommended_lots = max(spec.min_lot, recommended_lots)
        else:
            recommended_lots = 0.0

        # Volatility-Budget Parity Sizing runs BEFORE final max_lot & max_risk_cap clamps
        if (
            not kwargs.get("deterministic_quant", False)
            and isinstance(vol_parity_cfg, dict)
            and vol_parity_cfg.get("enabled", False)
            and entry_price > 0
            and (sl_distance_price > 0 or avg_atr is not None)
        ):
            target_usd = float(d_risk_amount_usd)
            if spec.pip_size > 0 and spec.pip_value_per_lot > 0:
                value_per_unit = spec.pip_value_per_lot / spec.pip_size
                effective_dist = sl_distance_price if sl_distance_price > 0 else (avg_atr or 0.0)
                if effective_dist > 0:
                    desired_lot = target_usd / (effective_dist * value_per_unit)
                    if desired_lot < spec.min_lot:
                        rejections.append(
                            f"Volatility-parity lot ({desired_lot:.4f}) < broker min_lot ({spec.min_lot}); skipped to prevent oversizing"
                        )
                        recommended_lots = 0.0
                    else:
                        recommended_lots = self._round_lots(desired_lot, spec.lot_step)

        # Final hard ceilings: max_lot_per_symbol, broker spec.max_lot, and max_risk_cap
        max_lot_cfg = risk_cfg.get("max_lot_per_symbol")
        if max_lot_cfg is None:
            max_lot_cfg = risk_cfg.get("max_lot_size")
        if max_lot_cfg is not None:
            recommended_lots = min(float(max_lot_cfg), recommended_lots)
        if spec.max_lot > 0:
            recommended_lots = min(spec.max_lot, recommended_lots)
        recommended_lots = self._round_lots(recommended_lots, spec.lot_step)

        if recommended_lots > 0.0 and recommended_lots < spec.min_lot:
            rejections.append(f"Capped lot size ({recommended_lots}) is below broker minimum ({spec.min_lot})")
            recommended_lots = 0.0

        actual_risk_usd = (recommended_lots * sl_distance_pips * spec.pip_value_per_lot) / cent_risk_divisor
        if actual_risk_usd > max_risk_cap:
            rejections.append(
                f"Actual risk (${actual_risk_usd:.2f}) exceeds configured risk limit of ${max_risk_cap:.2f}"
            )

        # Notional leverage cap (<= 20x equity) & free margin headroom check
        if spec.contract_size > 0 and entry_price > 0 and recommended_lots > 0:
            from monika.domain.market.instrument_identity import is_equity_cfd_symbol, strip_broker_affixes

            is_eq = is_equity_cfd_symbol(symbol)
            clean_alpha = strip_broker_affixes(symbol)
            is_forex = (not is_eq) and len(clean_alpha) == 6 and clean_alpha.isalpha()
            if is_forex and clean_alpha.startswith("USD"):
                notional_per_lot = spec.contract_size
            elif is_forex and not clean_alpha.endswith("USD"):
                base_curr = clean_alpha[:3]
                base_to_usd = G10_USD_RATES.get(base_curr, 1.0)
                if base_curr in ("CAD", "CHF", "JPY"):
                    base_to_usd = 1.0 / base_to_usd if base_to_usd > 0 else 1.0
                notional_per_lot = spec.contract_size * base_to_usd
            else:
                notional_per_lot = spec.contract_size * entry_price
            notional = recommended_lots * notional_per_lot

            max_notional = account_equity * 20
            if notional > max_notional:
                capped_lots = max_notional / notional_per_lot if notional_per_lot > 0 else 0.0
                capped_lots = self._round_lots(capped_lots, spec.lot_step)
                if capped_lots < spec.min_lot:
                    rejections.append(f"Notional cap reduced lot size below minimum ({spec.min_lot})")
                else:
                    if capped_lots < recommended_lots:
                        logger.info(
                            f"[{symbol}] Lot size capped from {recommended_lots} to {capped_lots} "
                            f"(notional exposure limit: {max_notional:.0f} USD)"
                        )
                        recommended_lots = capped_lots
                        notional = recommended_lots * notional_per_lot

            min_margin_level_pct = float(risk_cfg.get("min_margin_level_pct", 200.0))
            cur_used_margin = float(live_used_margin or 0.0)
            est_pos_margin = mt5_margin_usd
            if est_pos_margin is None and notional > 0:
                default_margin_rate = 0.20 if is_eq else 0.01
                est_pos_margin = notional * default_margin_rate

            if est_pos_margin and est_pos_margin > 0 and min_margin_level_pct > 0:
                max_total_margin = account_equity / (min_margin_level_pct / 100.0)
                remaining_margin_budget = max_total_margin - cur_used_margin
                if est_pos_margin > remaining_margin_budget:
                    if remaining_margin_budget <= 0 or recommended_lots <= 0:
                        rejections.append(
                            f"Insufficient free margin headroom to maintain >= {min_margin_level_pct:.0f}% margin level"
                        )
                    else:
                        margin_scale = remaining_margin_budget / est_pos_margin
                        scaled_lots = self._round_lots(recommended_lots * margin_scale, spec.lot_step)
                        if scaled_lots < spec.min_lot:
                            rejections.append(
                                f"Margin buffer guard (>={min_margin_level_pct:.0f}%) reduced lot below min_lot ({spec.min_lot})"
                            )
                        else:
                            logger.info(
                                f"[{symbol}] Margin buffer scaled lots {recommended_lots} -> {scaled_lots} "
                                f"(projected margin={cur_used_margin + est_pos_margin:.2f}, budget={max_total_margin:.2f})"
                            )
                            recommended_lots = scaled_lots

        # 6. R:R ratio check
        rr_ratio: float | None = None
        if take_profit is not None:
            tp_distance = abs(take_profit - entry_price)
            rr_ratio = tp_distance / sl_distance_price if sl_distance_price > 0 else None
            if rr_ratio is not None and (rr_ratio + 1e-4) < self.min_rr:
                rejections.append(
                    f"R:R ratio {rr_ratio:.2f} is below minimum {self.min_rr:.1f}. Move TP or tighten SL."
                )

        is_valid = len(rejections) == 0
        if not is_valid:
            recommended_lots = 0.0

        result = SizingResult(
            symbol=symbol,
            direction=direction,
            entry_price=entry_price,
            stop_loss=stop_loss,
            take_profit=take_profit,
            account_equity=account_equity,
            risk_percent=risk_pct,
            risk_amount_usd=risk_amount_usd,
            sl_distance_price=sl_distance_price,
            sl_distance_pips=sl_distance_pips,
            pip_value_per_lot=spec.pip_value_per_lot,
            raw_lots=raw_lots,
            recommended_lots=recommended_lots,
            rr_ratio=rr_ratio,
            is_valid=is_valid,
            rejection_reasons=rejections,
            instrument_spec_source=getattr(spec, "_source", "default"),
            metadata={"streak_scaled": streak_applied, "streak_scale_mult": streak_scale_mult}
            if streak_applied
            else {},
        )

        if emit_log:
            log_level = logging.DEBUG if is_backtest_run else (logging.INFO if is_valid else logging.WARNING)
            logger.log(log_level, f"PositionSizing: {result.summary()}")
        return result

    def calculate(
        self,
        symbol: str,
        direction: str,
        entry_price: float,
        stop_loss: float,
        take_profit: float | None,
        account_equity: float,
        risk_percent_override: float | None = None,
        vix_level: float | None = None,
        is_backtest: bool = False,
        **kwargs,
    ) -> SizingResult:
        """
        Menghitung lot untuk trade yang diusulkan (synchronous fallback).

        PERINGATAN (R-7): Method synchronous ini TIDAK menerapkan ADX regime sizing
        multiplier (0.5x di ranging market / ADX < 20). Untuk production, selalu gunakan
        `calculate_with_session()` yang memiliki akses DB dan menerapkan semua multipliers.

        Gunakan `calculate()` HANYA untuk:
        - Testing / unit tests (tanpa DB)
        - Kalkulasi preview/estimasi (bukan untuk eksekusi nyata)

        Untuk eksekusi nyata, lihat execution_service.py yang sudah menggunakan
        `calculate_with_session()`.
        """
        logger.warning(
            "[PositionSizer] calculate() (sync) called — ADX regime multiplier NOT applied. "
            "Use calculate_with_session() for production trading."
        )
        raw_input_risk = risk_percent_override if risk_percent_override is not None else self._current_risk_percent()
        risk_cfg = self._risk_cfg()
        slot_decay = kwargs.get("slot_decay_multiplier")
        signal_risk_mult = kwargs.get("signal_risk_multiplier")
        enforce_ceiling = bool(kwargs.get("enforce_risk_ceiling", False))
        risk_pct, risk_ceiling = self._resolve_bounded_risk_percent(
            raw_input_risk,
            risk_cfg,
            symbol,
            signal_mult=signal_risk_mult,
            slot_decay_mult=slot_decay,
            enforce_ceiling=enforce_ceiling,
        )
        ai_mult = self._resolve_ai_risk_multiplier(
            risk_cfg=risk_cfg,
            is_ai_discretionary=bool(kwargs.get("is_ai_discretionary", False)),
            source_strategy_id=kwargs.get("source_strategy_id"),
            decision_source=kwargs.get("decision_source"),
        )
        if ai_mult != 1.0:
            risk_pct *= ai_mult
            if risk_ceiling is not None and ai_mult < 1.0:
                risk_ceiling *= ai_mult

        is_cent = bool(risk_cfg.get("is_cent_account", False))
        try:
            equity_val = float(account_equity)
        except TypeError, ValueError:
            equity_val = 0.0
        if not math.isfinite(equity_val) or equity_val <= 0:
            equity_val = 0.0
        elif is_cent and equity_val > 1000 and kwargs.get("normalize_cent", True):
            equity_val = equity_val / 100.0

        try:
            entry_val = float(entry_price)
        except TypeError, ValueError:
            entry_val = 0.0
        try:
            sl_val = float(stop_loss)
        except TypeError, ValueError:
            sl_val = 0.0
        tp_val: float | None = take_profit
        if take_profit is not None:
            try:
                tp_val = float(take_profit)
            except TypeError, ValueError:
                tp_val = None

        vix_thresholds = risk_cfg.get("vix_thresholds", {}) if isinstance(risk_cfg, dict) else {}
        if risk_cfg.get("vix_risk_adjustment", True) and vix_level is not None:
            try:
                vix_val = float(vix_level)
            except TypeError, ValueError:
                vix_val = float("nan")
            normal = vix_thresholds.get("normal", 15)
            caution = vix_thresholds.get("caution", 20)
            defensive = vix_thresholds.get("defensive", 25)
            pause_thr = vix_thresholds.get("pause", 30)
            if not math.isfinite(vix_val):
                risk_pct *= 0.25
            elif vix_val < normal:
                pass
            elif normal <= vix_val < caution:
                risk_pct *= 0.85
            elif caution <= vix_val < defensive:
                risk_pct *= 0.70
            elif defensive <= vix_val < pause_thr:
                risk_pct *= 0.50
            else:
                risk_pct *= 0.25

        if risk_ceiling is not None and risk_pct > risk_ceiling:
            risk_pct = risk_ceiling

        spec = self._get_instrument_spec(symbol)
        if spec is None:
            return self._invalid(
                symbol,
                direction,
                entry_val,
                sl_val,
                tp_val,
                equity_val,
                risk_pct,
                [f"Instrument specifications unavailable for {symbol}"],
            )

        is_backtest_run = is_backtest or bool(kwargs.get("is_backtest", False))
        return self._calculate_core(
            symbol=symbol,
            direction=direction,
            entry_price=entry_val,
            stop_loss=sl_val,
            take_profit=tp_val,
            account_equity=equity_val,
            risk_pct=risk_pct,
            spec=spec,
            is_cent=is_cent,
            is_backtest_run=is_backtest_run,
            emit_log=True,
            **kwargs,
        )

    # ------------------------------------------------------------------
    # Instrument spec resolution
    # ------------------------------------------------------------------

    async def _get_instrument_spec_dynamic(
        self, session, symbol: str, as_of: datetime | None = None
    ) -> InstrumentSpec | None:
        """Dapatkan spec dengan pip value USDJPY dihitung dari harga terkini."""
        # Try MT5 live data
        if self._mt5 is not None:
            try:
                async with asyncio.timeout(5.0):
                    info = await self._mt5.get_symbol_info(symbol)
                if info is not None:
                    digits = info.get("digits", 5)
                    point = info.get("point", 0.00001)
                    point_multiplier = 10 if digits in (5, 3) else 1
                    pip_size = point * point_multiplier

                    stops_pts = info.get("stops_level", 0)
                    stops_pips = (stops_pts * point) / pip_size if stops_pts > 0 and pip_size > 0 else 0.0

                    from monika.domain.market.instrument_identity import is_equity_cfd_symbol

                    tick_size = float(info.get("tick_size") or info.get("trade_tick_size") or 0.00001) or 0.00001
                    default_cs = 100.0 if is_equity_cfd_symbol(symbol) else 100000.0
                    contract_size = float(info.get("contract_size") or info.get("trade_contract_size") or default_cs)
                    raw_tick_val = info.get("tick_value")
                    if raw_tick_val is None:
                        raw_tick_val = info.get("trade_tick_value")
                    tick_value = float(raw_tick_val) if raw_tick_val is not None else 0.0
                    if tick_value <= 0.0:
                        tick_value = contract_size * tick_size if is_equity_cfd_symbol(symbol) else 1.0
                    pip_value_usd = tick_value * (1.0 / tick_size) * pip_size

                    spec = InstrumentSpec(
                        symbol=symbol,
                        pip_size=pip_size,
                        pip_value_usd=pip_value_usd,
                        contract_size=contract_size,
                        min_lot=float(info.get("volume_min", 0.01) or 0.01),
                        max_lot=float(
                            info.get("volume_max", 500.0 if is_equity_cfd_symbol(symbol) else 100.0) or 100.0
                        ),
                        lot_step=float(info.get("volume_step", 0.01) or 0.01),
                        digits=digits,
                        stops_level_pips=stops_pips,
                    )
                    spec._source = "mt5_live"
                    return spec
            except Exception as e:
                logger.debug(f"MT5 symbol info unavailable for {symbol}: {e}")

        from monika.domain.market.instrument_identity import is_equity_cfd_symbol, strip_broker_affixes

        if is_equity_cfd_symbol(symbol):
            return make_equity_cfd_spec(symbol)

        clean_affix = strip_broker_affixes(symbol)
        # Fallback
        if symbol in DEFAULT_INSTRUMENTS or clean_affix in DEFAULT_INSTRUMENTS:
            import dataclasses

            key = symbol if symbol in DEFAULT_INSTRUMENTS else clean_affix
            spec = dataclasses.replace(DEFAULT_INSTRUMENTS[key], symbol=symbol)

            # Update USD-base pip value berdasarkan harga terkini dari DB
            if symbol in ("USDJPY", "USDCAD", "USDCHF"):
                try:
                    from monika.domain.ports import get_default_risk_data_provider

                    repo = get_default_risk_data_provider(session=session)
                    if repo is not None:
                        bars = await repo.get_recent_price_bars(
                            symbol=symbol, timeframe="H4", limit=1, as_of=as_of, session=session
                        )
                        if bars and bars[-1].get("close", 0) > 0:
                            dynamic_pip_value = (spec.contract_size * spec.pip_size) / float(bars[-1]["close"])
                            spec = dataclasses.replace(spec, pip_value_usd=round(dynamic_pip_value, 4))
                except Exception as dyn_err:
                    logger.debug(f"[{symbol}] Failed to dynamically update pip value from DB: {dyn_err}")

            spec._source = "default"
            return spec

        # Fallback to canonical SSOT get_instrument_spec (returns None for unrecognized symbols)
        fallback_spec = get_instrument_spec(symbol, mt5_client=self._mt5)
        if fallback_spec:
            return fallback_spec

        # Unknown symbol
        logger.error(f"Unknown symbol {symbol} — no MT5 or default instrument specification available.")
        return None

    def _get_instrument_spec(self, symbol: str) -> InstrumentSpec | None:
        """Dapatkan spesifikasi instrumen dari broker client (live) atau gunakan default fallback SSOT."""
        if self._mt5 is not None:
            try:
                info: Any = None
                if hasattr(self._mt5, "symbol_info") and callable(self._mt5.symbol_info):
                    info = self._mt5.symbol_info(symbol)
                elif hasattr(self._mt5, "get_symbol_info_sync") and callable(self._mt5.get_symbol_info_sync):
                    info = self._mt5.get_symbol_info_sync(symbol)
                elif hasattr(self._mt5, "get_instrument_spec") and callable(self._mt5.get_instrument_spec):
                    info = self._mt5.get_instrument_spec(symbol)
                parsed = parse_broker_symbol_info(symbol, info)
                if parsed is not None:
                    return parsed
            except Exception as e:
                logger.debug(f"Broker symbol info unavailable for {symbol}: {e}")

        spec = get_instrument_spec(symbol, mt5_client=None)
        if spec is not None:
            spec._source = "default"
            return spec

        # Unknown symbol — reject sizing safely
        logger.error(f"Unknown symbol {symbol} — no MT5 or default instrument specification available.")
        return None

    @staticmethod
    def _round_lots(raw: float, step: float) -> float:
        """Bulatkan ke bawah ke step lot terdekat (delegates to pure Decimal helper)."""
        return round_lots_down(raw, step)

    def calculate_by_atr(
        self,
        symbol: str,
        account_equity: float,
        avg_atr: float,
        risk_percent: float | None = None,
        atr_multiplier: float = 1.5,
    ) -> float:
        """
        Kalkulasi ukuran lot berbasis volatilitas ATR secara fail-closed pada input non-finite / <= 0.
        """
        try:
            atr_val = float(avg_atr)
            eq_val = float(account_equity)
            mult_val = float(atr_multiplier)
            risk_pct = float(risk_percent if risk_percent is not None else self.risk_percent)
        except TypeError, ValueError:
            return 0.0

        if not (
            math.isfinite(atr_val)
            and atr_val > 0.0
            and math.isfinite(eq_val)
            and eq_val > 0.0
            and math.isfinite(mult_val)
            and mult_val > 0.0
            and math.isfinite(risk_pct)
            and risk_pct > 0.0
        ):
            return 0.0

        spec = self._get_instrument_spec(symbol)
        if spec is None:
            return 0.0
        risk_usd = eq_val * (risk_pct / 100.0)
        sl_distance = atr_val * mult_val
        if spec.pip_size > 0 and spec.pip_value_per_lot > 0:
            value_per_unit = spec.pip_value_per_lot / spec.pip_size
            denom = sl_distance * value_per_unit
            if denom > 0 and math.isfinite(denom):
                lots = self._round_lots(risk_usd / denom, spec.lot_step)
                max_lot_cfg = self.settings.get("trading", {}).get("risk", {}).get("max_lot_per_symbol")
                if max_lot_cfg is None:
                    max_lot_cfg = self.settings.get("trading", {}).get("risk", {}).get("max_lot_size")
                if max_lot_cfg is not None:
                    lots = min(float(max_lot_cfg), lots)
                if spec.max_lot > 0:
                    lots = min(spec.max_lot, lots)
                lots = self._round_lots(lots, spec.lot_step)
                if lots < spec.min_lot:
                    logger.warning(
                        f"[{symbol}] ATR calculated lot size {lots} is below minimum {spec.min_lot} "
                        f"for risk budget ${risk_usd:.2f}. Rejected (0.0 lots)."
                    )
                    return 0.0
                return lots
        return 0.0

    @staticmethod
    def _invalid(symbol, direction, entry, sl, tp, equity, risk_pct, reasons) -> SizingResult:
        """Pintasan untuk langsung mengembalikan hasil invalid."""
        return SizingResult(
            symbol=symbol,
            direction=direction,
            entry_price=entry,
            stop_loss=sl,
            take_profit=tp,
            account_equity=equity,
            risk_percent=risk_pct,
            risk_amount_usd=0,
            sl_distance_price=0,
            sl_distance_pips=0,
            pip_value_per_lot=0,
            raw_lots=0,
            recommended_lots=0,
            rr_ratio=None,
            is_valid=False,
            rejection_reasons=reasons,
        )


async def calculate_lot_size(
    symbol: str,
    entry_price: float,
    stop_loss: float,
    risk_pct: float = 1.0,
    direction: str | None = None,
    session: Any | None = None,
    settings: dict | None = None,
    mt5_client: Any | None = None,
    account_equity: float | None = None,
    position_sizer: PositionSizer | None = None,
    **kwargs,
) -> dict:
    """Helper fungsi publik untuk perhitungan lot size deterministik (fail-closed)."""
    sizer = (
        position_sizer if position_sizer is not None else PositionSizer(settings=settings or {}, mt5_client=mt5_client)
    )

    raw_atr = kwargs.get("avg_atr") if "avg_atr" in kwargs else kwargs.get("atr")
    if raw_atr is not None:
        try:
            atr_val = float(raw_atr)
        except TypeError, ValueError:
            atr_val = float("nan")
        if not math.isfinite(atr_val) or atr_val <= 0:
            res = sizer._invalid(
                symbol,
                str(direction or ""),
                entry_price,
                stop_loss,
                None,
                0.0,
                risk_pct,
                [f"Invalid ATR value {raw_atr!r} (fail-closed)"],
            )
            return {
                "symbol": res.symbol,
                "direction": res.direction,
                "recommended_lots": res.recommended_lots,
                "raw_lots": res.raw_lots,
                "risk_amount_usd": res.risk_amount_usd,
                "risk_percent": res.risk_percent,
                "sl_pips": res.sl_distance_pips,
                "pip_value": res.pip_value_per_lot,
                "is_valid": res.is_valid,
                "rejection_reasons": res.rejection_reasons,
                "summary": res.summary(),
            }
        kwargs["avg_atr"] = atr_val

    norm_dir = try_normalize_direction(direction)
    if norm_dir is None:
        if (
            direction is None
            and math.isfinite(float(entry_price))
            and math.isfinite(float(stop_loss))
            and float(entry_price) > 0
            and float(stop_loss) > 0
            and float(entry_price) != float(stop_loss)
        ):
            norm_dir = "buy" if float(stop_loss) < float(entry_price) else "sell"
        else:
            res = sizer._invalid(
                symbol,
                str(direction or ""),
                entry_price if isinstance(entry_price, (int, float)) and math.isfinite(entry_price) else 0.0,
                stop_loss if isinstance(stop_loss, (int, float)) and math.isfinite(stop_loss) else 0.0,
                None,
                0.0,
                risk_pct,
                [f"Invalid or ambiguous direction {direction!r} (fail-closed)"],
            )
            return {
                "symbol": res.symbol,
                "direction": res.direction,
                "recommended_lots": res.recommended_lots,
                "raw_lots": res.raw_lots,
                "risk_amount_usd": res.risk_amount_usd,
                "risk_percent": res.risk_percent,
                "sl_pips": res.sl_distance_pips,
                "pip_value": res.pip_value_per_lot,
                "is_valid": res.is_valid,
                "rejection_reasons": res.rejection_reasons,
                "summary": res.summary(),
            }

    if mt5_client is None and settings:
        from monika.domain.ports import get_default_broker_client

        mt5_client = get_default_broker_client(settings)
        sizer._mt5 = mt5_client

    res = await sizer.calculate_with_session(
        session=session,
        symbol=symbol,
        direction=norm_dir,
        entry_price=entry_price,
        stop_loss=stop_loss,
        account_equity=account_equity,
        risk_percent_override=risk_pct,
        **kwargs,
    )
    return {
        "symbol": res.symbol,
        "direction": res.direction,
        "recommended_lots": res.recommended_lots,
        "raw_lots": res.raw_lots,
        "risk_amount_usd": res.risk_amount_usd,
        "risk_percent": res.risk_percent,
        "sl_pips": res.sl_distance_pips,
        "pip_value": res.pip_value_per_lot,
        "is_valid": res.is_valid,
        "rejection_reasons": res.rejection_reasons,
        "summary": res.summary(),
    }
