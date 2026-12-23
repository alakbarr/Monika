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
from dataclasses import dataclass, field
from datetime import UTC, datetime
import logging
import math
from typing import Any

from monika.core.config.risk_defaults import DEFAULT_VIX_THRESHOLDS
from monika.core.config.trading_mode import resolve_trading_mode
import monika.core.primitives.clock as clock
from monika.domain.market.direction import try_normalize_direction
from monika.domain.risk._cppi_sizing_hook import resolve_session_risk_and_cppi
from monika.domain.risk._sizing_core import (
    apply_vix_multiplier,
    calculate_core_sizing,
    clamp_single_trade_risk_cap,
    get_regime_size_multiplier,
    resolve_ai_risk_multiplier,
    resolve_bounded_risk_percent,
    resolve_instrument_spec_dynamic,
    resolve_instrument_spec_sync,
    sizing_result_to_dict,
)
from monika.domain.risk.instruments.instruments import (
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
from monika.domain.risk.position_math import round_lots_down

logger = logging.getLogger(__name__)


@dataclass
class SizingResult:
    """Hasil perhitungan ukuran posisi (lot)."""

    symbol: str
    direction: str
    entry_price: float
    stop_loss: float
    take_profit: float | None
    account_equity: float
    risk_percent: float
    risk_amount_usd: float
    sl_distance_price: float
    sl_distance_pips: float
    pip_value_per_lot: float
    raw_lots: float
    recommended_lots: float
    rr_ratio: float | None
    is_valid: bool
    rejection_reasons: list[str] = field(default_factory=list)
    calculated_at: datetime = field(default_factory=clock.now)
    instrument_spec_source: str = "default"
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


class PositionSizer:
    """Menghitung rekomendasi ukuran lot berdasarkan parameter risiko dan equity."""

    def __init__(self, settings: dict | None = None, mt5_client=None, **kwargs):
        if settings is None:
            settings = kwargs.get("settings") or {}
        risk_cfg = kwargs.get("risk_cfg")
        if risk_cfg is None:
            trading_cfg = settings.get("trading") or {}
            risk_cfg = trading_cfg.get("risk") or settings.get("risk") or {}
        self._explicit_risk_cfg = kwargs.get("risk_cfg")
        self.settings = settings
        self.risk_percent: float = float(risk_cfg.get("risk_percent_per_trade", 1.0))
        self.min_rr: float = float(risk_cfg.get("min_rr_ratio", 1.5))
        self._mt5 = mt5_client or kwargs.get("client")

    def _risk_cfg(self) -> dict[str, Any]:
        if isinstance(self.settings, dict):
            trading_cfg = self.settings.get("trading") or {}
            cfg = trading_cfg.get("risk") or self.settings.get("risk") or {}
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
        if isinstance(raw, bool):
            return float("nan")
        try:
            val = float(raw)
        except TypeError, ValueError:
            return float("nan")
        if not math.isfinite(val):
            return float("nan")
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
        strategy_id: str | None = None,
    ) -> tuple[float, float | None]:
        return resolve_bounded_risk_percent(
            self,
            base_pct,
            risk_cfg,
            symbol,
            signal_mult=signal_mult,
            slot_decay_mult=slot_decay_mult,
            enforce_ceiling=enforce_ceiling,
            strategy_id=strategy_id,
        )

    def _resolve_ai_risk_multiplier(
        self,
        *,
        risk_cfg: dict[str, Any],
        is_ai_discretionary: bool = False,
        source_strategy_id: str | None = None,
        decision_source: str | None = None,
    ) -> float:
        return resolve_ai_risk_multiplier(
            self.settings,
            risk_cfg=risk_cfg,
            is_ai_discretionary=is_ai_discretionary,
            source_strategy_id=source_strategy_id,
            decision_source=decision_source,
        )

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
        return await get_regime_size_multiplier(
            session, symbol, self.settings, as_of=as_of, override_mult=override_mult
        )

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
            entry_price = 0.0 if isinstance(entry_price, bool) else float(entry_price)
        except TypeError, ValueError:
            entry_price = 0.0
        try:
            stop_loss = 0.0 if isinstance(stop_loss, bool) else (float(stop_loss) if stop_loss is not None else 0.0)
        except TypeError, ValueError:
            stop_loss = 0.0
        if take_profit is not None:
            try:
                take_profit = float("nan") if isinstance(take_profit, bool) else float(take_profit)
            except TypeError, ValueError:
                take_profit = float("nan")

        eq_bad = isinstance(account_equity, bool)
        try:
            eq_parsed = float(account_equity) if (account_equity is not None and not eq_bad) else None
        except TypeError, ValueError:
            eq_parsed = float("nan")

        if norm_dir is None:
            eq_f = eq_parsed if (eq_parsed is not None and math.isfinite(eq_parsed)) else 0.0
            rp_f = risk_percent_override if risk_percent_override is not None else self.risk_percent
            return self._invalid(
                symbol,
                str(direction or ""),
                entry_price,
                stop_loss,
                take_profit,
                eq_f,
                rp_f,
                [f"Invalid trade direction {direction!r} (fail-closed)"],
            )

        if account_equity is not None and (eq_parsed is None or not math.isfinite(eq_parsed) or eq_parsed <= 0):
            eq_f = eq_parsed if (eq_parsed is not None and math.isfinite(eq_parsed)) else 0.0
            rp_f = risk_percent_override if risk_percent_override is not None else self.risk_percent
            return self._invalid(
                symbol,
                norm_dir,
                entry_price,
                stop_loss,
                take_profit,
                eq_f,
                rp_f,
                ["Account equity is zero, negative, or non-finite (blown account protection)"],
            )

        is_cent = False
        is_paper = True
        settings_dict = self.settings if isinstance(self.settings, dict) else {}
        mode_spec = resolve_trading_mode(settings_dict)
        is_paper = mode_spec.is_paper
        if settings_dict:
            is_cent = bool(settings_dict.get("trading", {}).get("risk", {}).get("is_cent_account", False))
        if kwargs.get("is_paper") is not None:
            is_paper = bool(kwargs["is_paper"])

        direction = norm_dir
        is_backtest_run = bool(kwargs.get("is_backtest", False)) or (as_of is not None)
        live_used_margin: float = 0.0
        account_info = kwargs.get("account_info")
        from monika.core.config.settings import is_explicit_paper_mode, is_live_broker_account_payload

        skip_live_eq = is_paper and is_explicit_paper_mode(settings_dict)
        mt5_client = self._mt5
        info: Any = account_info if isinstance(account_info, dict) else None
        if info is not None or (mt5_client is not None and not skip_live_eq):
            try:
                if info is None and mt5_client is not None:
                    async with asyncio.timeout(5.0):
                        fetched = await mt5_client.get_account_info()
                    if not (is_paper and is_live_broker_account_payload(fetched)):
                        info = fetched
                if info:
                    if info.get("is_cent_account"):
                        is_cent = True
                    raw_margin = info.get("margin")
                    if raw_margin is not None:
                        live_used_margin = float(raw_margin) / (100.0 if is_cent else 1.0)
                    if account_equity is None:
                        raw_eq = info.get("normalized_equity") if is_cent else info.get("equity")
                        live_equity = float(raw_eq or 0.0)
                        if not math.isfinite(live_equity) or live_equity <= 0:
                            eq_f = live_equity if math.isfinite(live_equity) else 0.0
                            rp_f = (
                                risk_percent_override
                                if risk_percent_override is not None
                                else self._current_risk_percent()
                            )
                            return self._invalid(
                                symbol,
                                norm_dir,
                                entry_price,
                                stop_loss,
                                take_profit,
                                eq_f,
                                rp_f,
                                ["Live account equity is zero, negative, or non-finite (blown account protection)"],
                            )
                        account_equity = live_equity
            except Exception as e:
                logger.debug(f"Failed to fetch live account info for sizing: {e}")

        if account_equity is None or not math.isfinite(float(account_equity)) or float(account_equity) <= 0:
            if not is_paper and not is_backtest_run:
                rp_f = risk_percent_override if risk_percent_override is not None else self._current_risk_percent()
                return self._invalid(
                    symbol,
                    norm_dir,
                    entry_price,
                    stop_loss,
                    take_profit,
                    0.0,
                    rp_f,
                    ["Live account equity unavailable from broker (fail-closed)"],
                )
            account_equity = float(mode_spec.initial_balance)
        elif is_cent and account_equity > 1000 and kwargs.get("normalize_cent", True):
            account_equity = account_equity / 100.0

        risk_cfg = self._risk_cfg()
        if risk_percent_override is not None:
            raw_input_risk = risk_percent_override
        else:
            from monika.core.risk.quant_scorecard import is_macro_council_source

            if is_macro_council_source(kwargs.get("source_strategy_id"), kwargs.get("decision_source")):
                raw_cfg_risk = risk_cfg.get("ai_council_risk_percent_per_trade")
                raw_input_risk = float(0.40 if raw_cfg_risk is None else raw_cfg_risk)
                use_tier_cfg = risk_cfg.get("ai_council_use_judge_tier_sizing")
                jt_mult = kwargs.get("judge_tier_multiplier")
                if (
                    (True if use_tier_cfg is None else bool(use_tier_cfg))
                    and jt_mult is not None
                    and not isinstance(jt_mult, bool)
                    and math.isfinite(float(jt_mult))
                    and float(jt_mult) > 0.0
                ):
                    raw_input_risk *= float(jt_mult)
            else:
                raw_input_risk = self._current_risk_percent()
        deterministic_quant = bool(kwargs.get("deterministic_quant", False))
        enforce_ceiling = bool(kwargs.get("enforce_risk_ceiling", False))

        risk_pct, risk_ceiling = self._resolve_bounded_risk_percent(
            raw_input_risk,
            risk_cfg,
            symbol,
            signal_mult=kwargs.get("signal_risk_multiplier"),
            slot_decay_mult=kwargs.get("slot_decay_multiplier"),
            enforce_ceiling=enforce_ceiling,
            strategy_id=kwargs.get("source_strategy_id") or kwargs.get("strategy_id"),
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

        timesfm_meta = kwargs.get("timesfm_meta")
        if not isinstance(timesfm_meta, dict):
            timesfm_meta = None
        raw_cppi_ov = kwargs.get("cppi_multiplier")
        risk_pct, risk_ceiling, streak_applied, streak_scale_mult, cppi_meta = await resolve_session_risk_and_cppi(
            sizer=self,
            session=session,
            symbol=symbol,
            direction=direction,
            entry_price=entry_price,
            account_equity=account_equity,
            risk_pct=risk_pct,
            base_risk_pct=base_risk_pct,
            risk_ceiling=risk_ceiling,
            risk_cfg=risk_cfg,
            settings_dict=settings_dict,
            vix_level=vix_level,
            as_of=as_of,
            is_paper=is_paper,
            is_backtest_run=is_backtest_run,
            enforce_ceiling=enforce_ceiling,
            deterministic_quant=deterministic_quant,
            source_strategy_id=kwargs.get("source_strategy_id"),
            timesfm_meta=timesfm_meta,
            cppi_multiplier_override=float(raw_cppi_ov) if raw_cppi_ov is not None else None,
            vix3m_level=kwargs.get("vix3m_level"),
            vix3m_trading_days_age=kwargs.get("vix3m_trading_days_age"),
        )
        risk_pct, risk_ceiling = clamp_single_trade_risk_cap(risk_pct, risk_ceiling, risk_cfg)

        spec = await self._get_instrument_spec_dynamic(
            session,
            symbol,
            as_of=as_of,
            require_live_spec=(self._mt5 is not None and not is_paper and not is_backtest_run),
        )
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

        core_kw = {
            "symbol": symbol,
            "direction": direction,
            "entry_price": entry_price,
            "stop_loss": stop_loss,
            "take_profit": take_profit,
            "account_equity": account_equity,
            "risk_pct": risk_pct,
            "spec": spec,
            "is_cent": is_cent,
            "streak_applied": streak_applied,
            "streak_scale_mult": streak_scale_mult,
            "live_used_margin": live_used_margin,
            "is_backtest_run": is_backtest_run,
            "cppi_meta": cppi_meta,
            **kwargs,
        }
        mt5_margin_usd: float | None = None
        if self._mt5 is not None and hasattr(self._mt5, "calc_margin"):
            prelim = self._calculate_core(emit_log=False, **core_kw)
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

        return self._calculate_core(mt5_margin_usd=mt5_margin_usd, emit_log=True, **core_kw)

    def _calculate_core(self, **kwargs: Any) -> SizingResult:
        """Single canonical Decimal + fail-closed sizing engine shared by sync & async paths."""
        return calculate_core_sizing(self, SizingResult, **kwargs)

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
        """Menghitung lot untuk trade yang diusulkan (synchronous fallback)."""
        is_backtest_run = bool(is_backtest)
        if is_backtest_run:
            logger.debug(
                "[PositionSizer] calculate() (sync) called in backtest/offline mode — "
                "ADX regime multiplier NOT applied (dynamic session multipliers: "
                "VIX defensive default, TimesFM, EVT, streak, churn, dynamic DB pip value skipped)."
            )
        else:
            logger.warning(
                "[PositionSizer] calculate() (sync) called outside backtest mode — "
                "ADX regime multiplier NOT applied (dynamic session multipliers: "
                "VIX defensive default, TimesFM, EVT, streak, churn, dynamic DB pip value skipped). "
                "Use calculate_with_session() for production trading."
            )
        risk_cfg = self._risk_cfg()
        if risk_percent_override is not None:
            raw_input_risk = risk_percent_override
        else:
            from monika.core.risk.quant_scorecard import is_macro_council_source

            if is_macro_council_source(kwargs.get("source_strategy_id"), kwargs.get("decision_source")):
                raw_cfg_risk = risk_cfg.get("ai_council_risk_percent_per_trade")
                raw_input_risk = float(0.40 if raw_cfg_risk is None else raw_cfg_risk)
                use_tier_cfg = risk_cfg.get("ai_council_use_judge_tier_sizing")
                jt_mult = kwargs.get("judge_tier_multiplier")
                if (
                    (True if use_tier_cfg is None else bool(use_tier_cfg))
                    and jt_mult is not None
                    and not isinstance(jt_mult, bool)
                    and math.isfinite(float(jt_mult))
                    and float(jt_mult) > 0.0
                ):
                    raw_input_risk *= float(jt_mult)
            else:
                raw_input_risk = self._current_risk_percent()
        enforce_ceiling = bool(kwargs.get("enforce_risk_ceiling", False))
        risk_pct, risk_ceiling = self._resolve_bounded_risk_percent(
            raw_input_risk,
            risk_cfg,
            symbol,
            signal_mult=kwargs.get("signal_risk_multiplier"),
            slot_decay_mult=kwargs.get("slot_decay_multiplier"),
            enforce_ceiling=enforce_ceiling,
            strategy_id=kwargs.get("source_strategy_id") or kwargs.get("strategy_id"),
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
            equity_val = 0.0 if isinstance(account_equity, bool) else float(account_equity)
        except TypeError, ValueError:
            equity_val = 0.0
        if not math.isfinite(equity_val) or equity_val <= 0:
            equity_val = 0.0
        elif is_cent and equity_val > 1000 and kwargs.get("normalize_cent", True):
            equity_val = equity_val / 100.0

        try:
            entry_val = 0.0 if isinstance(entry_price, bool) else float(entry_price)
        except TypeError, ValueError:
            entry_val = 0.0
        try:
            sl_val = 0.0 if isinstance(stop_loss, bool) else float(stop_loss)
        except TypeError, ValueError:
            sl_val = 0.0
        tp_val: float | None = take_profit
        if take_profit is not None:
            try:
                tp_val = float("nan") if isinstance(take_profit, bool) else float(take_profit)
            except TypeError, ValueError:
                tp_val = None

        risk_pct = apply_vix_multiplier(risk_pct, risk_cfg, vix_level, default_defensive=False)
        if risk_ceiling is not None and risk_pct > risk_ceiling:
            risk_pct = risk_ceiling
        risk_pct, risk_ceiling = clamp_single_trade_risk_cap(risk_pct, risk_ceiling, risk_cfg)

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

    async def _get_instrument_spec_dynamic(
        self,
        session,
        symbol: str,
        as_of: datetime | None = None,
        *,
        require_live_spec: bool = False,
    ) -> InstrumentSpec | None:
        """Dapatkan spec dengan pip value USDJPY dihitung dari harga terkini."""
        return await resolve_instrument_spec_dynamic(
            self._mt5,
            session,
            symbol,
            as_of=as_of,
            require_live_spec=require_live_spec,
        )

    def _get_instrument_spec(self, symbol: str) -> InstrumentSpec | None:
        """Dapatkan spesifikasi instrumen dari broker client (live) atau gunakan default fallback SSOT."""
        return resolve_instrument_spec_sync(self._mt5, symbol)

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
        """Kalkulasi ukuran lot berbasis volatilitas ATR secara fail-closed pada input non-finite / <= 0."""
        try:
            atr_val = float(avg_atr)
            eq_val = float(account_equity)
            mult_val = float(atr_multiplier)
            risk_pct = float(risk_percent if risk_percent is not None else self.risk_percent)
        except TypeError, ValueError:
            return 0.0

        if not all(math.isfinite(x) and x > 0.0 for x in (atr_val, eq_val, mult_val, risk_pct)):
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
        return SizingResult(symbol, direction, entry, sl, tp, equity, risk_pct, 0, 0, 0, 0, 0, 0, None, False, reasons)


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
            return sizing_result_to_dict(res)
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
            ep_f = entry_price if isinstance(entry_price, (int, float)) and math.isfinite(entry_price) else 0.0
            sl_f = stop_loss if isinstance(stop_loss, (int, float)) and math.isfinite(stop_loss) else 0.0
            res = sizer._invalid(
                symbol,
                str(direction or ""),
                ep_f,
                sl_f,
                None,
                0.0,
                risk_pct,
                [f"Invalid or ambiguous direction {direction!r} (fail-closed)"],
            )
            return sizing_result_to_dict(res)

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
    return sizing_result_to_dict(res)


__all__ = [
    "DEFAULT_GROUP_CAPS",
    "DEFAULT_GROUP_MAP",
    "DEFAULT_INSTRUMENTS",
    "DEFAULT_VIX_THRESHOLDS",
    "G10_USD_RATES",
    "InstrumentSpec",
    "KNOWN_FX_CURRENCIES",
    "PositionSizer",
    "SizingResult",
    "calculate_lot_size",
    "get_asset_group",
    "get_instrument_spec",
    "make_equity_cfd_spec",
    "parse_broker_symbol_info",
]
