# ==============================================================================
# File: domain/risk/evaluators/market_checks.py
# ==============================================================================

"""
Data freshness, VIX volatility, news window, rollover, and microstructure checks for RiskGate.
"""

from __future__ import annotations

import asyncio
import inspect
import logging
import math
from datetime import datetime, timedelta, UTC
from typing import Any

import monika.core.primitives.clock as clock
from monika.core.config.risk_defaults import DEFAULT_VIX_THRESHOLDS
from monika.core.risk.quant_scorecard import MACRO_COUNCIL_SLOT
from monika.domain.macro.regime_classifier import RegimeClassifier
from monika.domain.market.currency_utils import get_symbol_currencies
from monika.domain.market.instrument_identity import canonical_symbol, is_equity_cfd_symbol
from monika.domain.ports.macro_data_port import get_macro_data_port
from monika.domain.market.session_info import NY_TZ, assess_ny_weekend_gap_window
from monika.domain.risk.evaluators._council_risk_helpers import (
    classify_engine_leg,
    scope_entries_to_engine_leg,
)
from monika.domain.risk.evaluators.base import RiskEvaluatorBase
from monika.domain.market._global_council_specs import GLOBAL_ZERO_VOL_INDICES
from monika.domain.risk.position_sizing import SizingResult

logger = logging.getLogger(__name__)


class RiskMarketChecks(RiskEvaluatorBase):
    """Market condition, VIX, news event, and liquidity risk validation evaluator."""

    async def check_data_freshness(
        self, session: Any, symbol: str, as_of: datetime | None = None, is_backtest: bool = False
    ) -> tuple[bool, str]:
        """Tolak order jika data pasar (OHLCV/Indikator) basi atau tidak segar (hard gate)."""
        if is_backtest:
            return True, "backtest_freshness_ok"
        try:
            from monika.domain.ports import get_default_data_freshness_validator

            validate_data_freshness = get_default_data_freshness_validator()
            if validate_data_freshness is None:
                return False, "data_freshness_validator_not_configured"

            host_settings = self._host_settings()
            trading_cfg = host_settings.get("trading", {})
            mt5_cfg = trading_cfg.get("mt5", {}) if isinstance(trading_cfg, dict) else {}
            tfs = mt5_cfg.get("timeframes") or trading_cfg.get("timeframes") or ["M15", "H1", "H4", "D1"]
            validator_kwargs: dict[str, Any] = {}
            try:
                sig_params = inspect.signature(validate_data_freshness).parameters
            except TypeError, ValueError:
                sig_params = {}
            if "settings" in sig_params:
                validator_kwargs["settings"] = host_settings
            if "as_of" in sig_params and as_of is not None and clock.get_simulated_now() is not None:
                validator_kwargs["as_of"] = as_of
            freshness = await validate_data_freshness(session, [symbol], tfs, **validator_kwargs)
            if not freshness.get("ready", False):
                errors = "; ".join(freshness.get("errors", []))
                return False, f"Stale market data: {errors}"
            return True, "data_freshness_ok"
        except Exception as e:
            logger.warning(f"Data freshness check error for {symbol}: {e}")
            return False, f"Data freshness check failed: {e}"

    async def check_flash_crash_cooldown(self, symbol: str, is_backtest: bool = False) -> tuple[bool, str]:
        """Pastikan simbol tidak sedang dalam status karantina Flash Crash circuit breaker."""
        fc_det = getattr(self._host(), "flash_crash_detector", None)
        if fc_det is None:
            if not is_backtest and not self._resolve_is_paper(None):
                return False, "Flash crash detector unavailable in live mode (fail-closed)"
            return True, "flash_crash_not_active"
        if fc_det.is_symbol_blocked(symbol):
            return False, f"Symbol {symbol} is in cooldown after Flash Crash circuit breaker trigger."
        return True, "flash_crash_not_active"

    async def check_vix_threshold(
        self,
        session: Any,
        as_of: datetime | None = None,
        is_backtest: bool = False,
        symbol: str | None = None,
    ) -> tuple[bool, str]:
        """Block new positions when VIX exceeds the configured pause threshold."""
        if is_backtest:
            return True, "vix_threshold_backtest_ok"

        risk_cfg = self._host_settings().get("trading", {}).get("risk", {})
        vix_thresholds = risk_cfg.get("vix_thresholds", {}) or {}
        raw_pause = vix_thresholds.get("pause", DEFAULT_VIX_THRESHOLDS["pause"])
        raw_defensive = vix_thresholds.get("defensive", DEFAULT_VIX_THRESHOLDS["defensive"])
        if isinstance(raw_pause, bool) or isinstance(raw_defensive, bool):
            return False, "VIX thresholds configuration invalid (bool) — failing closed"
        try:
            pause_threshold = float(raw_pause)
            defensive_threshold = float(raw_defensive)
        except TypeError, ValueError:
            return False, "VIX thresholds configuration unparseable — failing closed"
        if (
            not math.isfinite(pause_threshold)
            or pause_threshold <= 0
            or not math.isfinite(defensive_threshold)
            or defensive_threshold <= 0
        ):
            return False, "VIX thresholds configuration non-finite or non-positive — failing closed"

        now = as_of or clock.now()
        repo = self._resolve_risk_provider(session)
        if repo is None:
            return False, "VIX volatility check failed: RiskDataProvider unavailable (fail-closed)"
        vix_rec = await repo.get_latest_vix_record(as_of=now, session=session)

        vix_close = defensive_threshold
        effective_is_paper = self._resolve_is_paper(None)
        if vix_rec is None:
            if not effective_is_paper and not is_backtest:
                return False, "VIX volatility data unavailable in database for live trade (fail-closed)"
            vix_age_days = 0.0
            vix_str_info = f"defaulting to {defensive_threshold} (Defensive Fail-Safe)"
        else:
            raw_close = vix_rec.get("close")
            raw_date = vix_rec.get("date")
            if isinstance(raw_close, bool):
                return False, f"VIX volatility value is invalid bool ({raw_close!r}) (fail-closed)"
            try:
                vix_close = float(raw_close)
            except TypeError, ValueError:
                vix_close = float("nan")
            if not math.isfinite(vix_close) or vix_close <= 0:
                return False, f"VIX volatility value is invalid/non-finite ({raw_close!r}) (fail-closed)"
            if not isinstance(raw_date, datetime):
                return False, f"VIX volatility timestamp is invalid ({raw_date!r}) (fail-closed)"
            now_dt = now if (hasattr(now, "tzinfo") and now.tzinfo) else now.replace(tzinfo=UTC)
            row_dt = raw_date if (hasattr(raw_date, "tzinfo") and raw_date.tzinfo) else raw_date.replace(tzinfo=UTC)
            vix_age_seconds = (now_dt - row_dt).total_seconds()
            if vix_age_seconds < -60.0:
                return (
                    False,
                    f"VIX volatility timestamp is in the future ({-vix_age_seconds:.0f}s skew) — failing closed",
                )
            vix_age_days = max(0.0, vix_age_seconds / 86400)
            vix_str_info = f"{vix_age_days:.1f} days old"

        if vix_rec is not None and vix_age_days > 3.0:
            is_weekend_or_monday = now.weekday() in (5, 6, 0)
            sym_u = canonical_symbol(symbol) if symbol else ""
            is_crypto_24_7 = bool(sym_u) and (
                sym_u in ("BTCUSD", "ETHUSD", "SOLUSD") or any(k in sym_u for k in ("BTC", "ETH", "SOL"))
            )
            if is_weekend_or_monday and vix_age_days <= 4.5:
                vix_str_info += " (weekend/Monday expected delay)"
            elif is_crypto_24_7 and vix_age_days <= 5.5:
                vix_str_info += " (24/7 crypto NYSE holiday tolerance)"
            else:
                return (
                    False,
                    f"VIX volatility data is stale ({vix_str_info}) — failing closed instead of assuming safe threshold",
                )

        if vix_close >= pause_threshold:
            return False, (
                f"VIX={vix_close:.1f} >= pause threshold {pause_threshold}. "
                f"Extreme market fear detected. All new positions blocked. "
                f"Trading resumes automatically when VIX drops below {pause_threshold}."
            )

        return True, f"VIX={vix_close:.1f} ({vix_str_info} - below threshold {pause_threshold})"

    async def assess_weekend_gap_risk(
        self, session: Any, symbol: str, as_of: datetime | None = None
    ) -> tuple[bool, str]:
        """Blokir entri saat akhir pekan untuk aset non-24/7 (America/New_York DST-aware)."""
        weekend_cfg = self._host_settings().get("trading", {}).get("weekend_management", {})
        exempted = weekend_cfg.get("exempted_symbols", ["BTCUSD", "ETHUSD", "SOLUSD"])
        gap_hours = int(weekend_cfg.get("gap_protection_hours", 2))

        sym_clean = canonical_symbol(symbol)
        exempt_norm = {canonical_symbol(s) for s in exempted}
        if sym_clean in exempt_norm or any(ex in sym_clean for ex in ("BTC", "ETH", "SOL")):
            return True, f"{symbol} is exempted (24/7)"

        now = as_of or clock.now()
        return assess_ny_weekend_gap_window(now, gap_protection_hours=gap_hours)

    async def check_rollover_window(self, symbol: str, as_of: datetime | None = None) -> tuple[bool, str]:
        """Blokir entri saat jeda rollover harian (spread membesar). BTC/ETH/SOL 24/7 kebal."""
        sym_clean = canonical_symbol(symbol)
        if sym_clean in ("BTCUSD", "ETHUSD", "SOLUSD") or any(ex in sym_clean for ex in ("BTC", "ETH", "SOL")):
            return True, f"{symbol} exempt from rollover check"

        now = as_of or clock.now()
        if now.tzinfo is None:
            now = now.replace(tzinfo=UTC)

        try:
            import zoneinfo

            ny_tz = zoneinfo.ZoneInfo("America/New_York")
            now_ny = now.astimezone(ny_tz)
            today_close = now_ny.replace(hour=17, minute=0, second=0, microsecond=0)
            diff_seconds = (now_ny - today_close).total_seconds()

            is_rollover = -300 <= diff_seconds <= 1800

            if is_rollover:
                window_start = today_close - timedelta(minutes=5)
                window_end = today_close + timedelta(minutes=30)
                start_utc = window_start.astimezone(UTC).strftime("%H:%M")
                end_utc = window_end.astimezone(UTC).strftime("%H:%M UTC")
                return False, (
                    f"Daily rollover window ({start_utc}-{end_utc}). Spreads are currently elevated. "
                    f"Current time: {now.strftime('%H:%M UTC')}. "
                    f"Retry after {end_utc}."
                )
        except Exception:
            hour = now.hour
            minute = now.minute
            is_rollover = (hour == 20 and minute >= 55) or (hour == 21 and minute <= 30)
            if is_rollover:
                return False, (
                    f"Daily rollover window (20:55-21:30 UTC). Spreads are currently elevated. "
                    f"Current time: {now.strftime('%H:%M UTC')}. "
                    f"Retry after 21:30 UTC."
                )

        return True, "Outside rollover window"

    async def check_news_window(
        self,
        session: Any,
        symbol: str,
        as_of: datetime | None = None,
        is_backtest: bool = False,
        is_paper: bool = True,
    ) -> tuple[bool, str]:
        if is_backtest:
            return True, "news_window_backtest_ok"
        currencies = get_symbol_currencies(symbol)
        now = as_of or clock.now()
        if now.tzinfo is None:
            now = now.replace(tzinfo=UTC)

        if is_equity_cfd_symbol(symbol):
            macro = get_macro_data_port(session)
            if macro is not None and await macro.has_active_earnings_blackout(symbol, now, window_hours=24.0):
                return False, f"Equity earnings blackout (+/-24h) active for {symbol}"

        repo = self._resolve_risk_provider(session)
        if repo is None:
            return False, "economic_calendar_provider_unavailable_blocked"

        news_window_minutes = int(getattr(self._host(), "news_window_minutes", 15))
        cal_status = await repo.get_economic_calendar_status(
            currencies=list(currencies),
            now=now,
            window_minutes=news_window_minutes,
            session=session,
        )
        latest_calendar_fetch = cal_status.get("latest_calendar_fetch")
        total_events = int(cal_status.get("total_events") or 0)
        has_future_coverage = bool(cal_status.get("has_future_coverage"))

        if total_events == 0 and latest_calendar_fetch is None:
            if is_paper:
                logger.warning(
                    "No economic calendar data exists in database. "
                    "Degraded mode: proceeding with warning instead of hard-block."
                )
                return True, "economic_calendar_empty_warning_pass"
            logger.error("No economic calendar data in database for live trade. Hard block.")
            return False, "economic_calendar_unavailable_blocked"

        if latest_calendar_fetch is not None:
            if not isinstance(latest_calendar_fetch, datetime):
                return False, f"Economic calendar fetch timestamp is invalid ({latest_calendar_fetch!r}) (fail-closed)"
            fetch_dt = (
                latest_calendar_fetch
                if latest_calendar_fetch.tzinfo is not None
                else latest_calendar_fetch.replace(tzinfo=UTC)
            )
            cal_age_seconds = (now - fetch_dt).total_seconds()
            if cal_age_seconds < -60.0:
                return (
                    False,
                    f"Economic calendar fetch timestamp is in the future ({-cal_age_seconds:.0f}s skew) — failing closed",
                )
            calendar_age_hours = max(0.0, cal_age_seconds / 3600)
        else:
            calendar_age_hours = 999.0

        stale_warning = ""
        is_crypto_weekend = False
        weekend_cfg = self._host_settings().get("trading", {}).get("weekend_management", {})
        exempted_symbols = weekend_cfg.get("exempted_symbols", ["BTCUSD", "ETHUSD", "SOLUSD"])
        sym_clean = canonical_symbol(symbol)
        exempt_norm = {canonical_symbol(s) for s in exempted_symbols}
        is_exempt = sym_clean in exempt_norm or any(c in sym_clean for c in ("BTC", "ETH", "SOL", "CRYPTO"))
        if is_exempt and now.weekday() in (5, 6) and has_future_coverage:
            is_crypto_weekend = True

        stale_limit = 60.0 if is_crypto_weekend else 8.0
        paper_stale_limit = 60.0 if is_crypto_weekend else 12.0

        if not is_paper and calendar_age_hours > stale_limit:
            return (
                False,
                f"Economic calendar data is {calendar_age_hours:.1f}h stale (>{stale_limit:.1f}h limit). Live trade blocked (fail-closed).",
            )
        if is_paper and calendar_age_hours > paper_stale_limit:
            return (
                False,
                f"Economic calendar data is {calendar_age_hours:.1f}h stale in paper mode (>{paper_stale_limit:.1f}h limit). Paper trade blocked to maintain parity.",
            )

        if calendar_age_hours > stale_limit:
            logger.warning(
                f"Economic calendar data is {calendar_age_hours:.1f}h old (threshold={stale_limit:.1f}h). "
                f"Degraded mode: proceeding with warning instead of hard-block."
            )
            stale_warning = f" [WARNING: Calendar data is {calendar_age_hours:.1f}h old — degraded mode]"
        elif calendar_age_hours > 4.0:
            stale_warning = (
                f" [WARNING: Calendar data is {calendar_age_hours:.1f}h old — check upcoming events manually]"
            )

        user_blacklisted_terms = cal_status.get("blacklisted_terms") or []
        for ev in cal_status.get("blacklist_events") or []:
            ev_time = ev.get("event_time")
            if ev_time is None:
                continue
            ev_name = ev.get("event_name") or ""
            if any(term in ev_name.upper() for term in user_blacklisted_terms):
                delta = abs((ev_time - now).total_seconds() / 60)
                return False, (
                    f"Event blacklisted by user preference: '{ev_name}' "
                    f"({ev.get('currency')}) at {ev_time.strftime('%H:%M UTC')} "
                    f"(~{delta:.0f}min away, window={news_window_minutes}min)"
                    f"{stale_warning}"
                )

        upcoming = cal_status.get("upcoming_high_impact")
        if isinstance(upcoming, dict) and upcoming.get("event_time") is not None:
            up_time = upcoming["event_time"]
            delta = abs((up_time - now).total_seconds() / 60)
            return False, (
                f"High-impact event within news window: '{upcoming.get('event_name', '')}' "
                f"({upcoming.get('currency')}) at {up_time.strftime('%H:%M UTC')} "
                f"(~{delta:.0f}min away, window={news_window_minutes}min)"
                f"{stale_warning}"
            )

        return True, f"no high-impact events in window{stale_warning}"

    async def check_schmitt_regime(
        self,
        session: Any,
        symbol: str,
        simulated_positions: list | None = None,
        is_backtest: bool = False,
        is_paper: bool | None = None,
        source_strategy_id: str | None = None,
        decision_source: str | None = None,
    ) -> tuple[bool, str]:
        """Check systemic correlation regime via Schmitt trigger (scoped per isolated hybrid engine leg)."""
        if is_backtest:
            return True, "schmitt_regime_backtest_exempt"
        try:
            from monika.domain.indicators.regime_detector import RegimeState, get_schmitt_regime_detector
            from monika.domain.market.instrument_identity import is_equity_cfd_symbol

            if is_equity_cfd_symbol(symbol) and bool(
                self._host_settings().get("trading", {}).get("risk", {}).get("slot_decay_weights")
            ):
                return True, f"{symbol} slot-decay equity portfolio exempt from Schmitt FUSED cap"

            detector = get_schmitt_regime_detector()
            if detector.state == RegimeState.FUSED:
                repo = self._resolve_risk_provider(session)
                if repo is None:
                    return False, "schmitt_regime_check_failed: RiskDataProvider unavailable"
                req_leg = classify_engine_leg(source_strategy_id, decision_source, symbol=symbol)
                if req_leg != "default":
                    if simulated_positions is not None:
                        entries = list(simulated_positions)
                    else:
                        entries = list(await repo.get_open_positions_detailed(is_paper=is_paper, session=session))
                    open_count = len(
                        scope_entries_to_engine_leg(
                            entries,
                            source_strategy_id=source_strategy_id,
                            decision_source=decision_source,
                            symbol=symbol,
                        )
                    )
                else:
                    open_count = await repo.count_open_positions(is_paper=is_paper, session=session)
                    if simulated_positions:
                        open_count += len(simulated_positions)
                if open_count >= 2:
                    return (
                        False,
                        f"Schmitt regime is FUSED (contagion density={detector.last_density:.2f}). Max 2 positions allowed (current={open_count})",
                    )
            return True, f"regime={detector.state.value} (density={detector.last_density:.2f})"
        except Exception as e:
            logger.warning(f"Schmitt regime check error: {e}")
            return False, f"schmitt_regime_check_failed: {e}"

    async def check_macro_regime(
        self,
        session: Any,
        symbol: str,
        direction: str,
        as_of: datetime | None = None,
        is_backtest: bool = False,
        proposal: Any = None,
    ) -> tuple[bool, str]:
        """Deterministic Macro Regime & Sovereign Flow admissibility (RegimeClassifier)."""
        try:
            eff_now = as_of or clock.now()
            eod_cutoff = clock.get_eod_cutoff(eff_now)
            _raw_pmeta = getattr(proposal, "metadata", None)
            p_meta: dict[str, Any] = _raw_pmeta if isinstance(_raw_pmeta, dict) else {}
            _raw_ptmeta = getattr(proposal, "_trade_meta", None)
            p_tmeta: dict[str, Any] = _raw_ptmeta if isinstance(_raw_ptmeta, dict) else {}
            p_strat = str(
                getattr(proposal, "source_strategy_id", None)
                or p_meta.get("source_strategy_id")
                or p_tmeta.get("source_strategy_id")
                or (proposal.get("source_strategy_id") if isinstance(proposal, dict) else "")
                or ""
            ).strip()
            trading_cfg = self._host_settings().get("trading", {})
            edge_cfg = trading_cfg.get("edge_strategy", {}) if isinstance(trading_cfg, dict) else {}
            risk_cfg = trading_cfg.get("risk", {}) if isinstance(trading_cfg, dict) else {}
            raw_exempt = (
                edge_cfg.get("macro_gate_exempt_strategies")
                if isinstance(edge_cfg, dict) and edge_cfg.get("macro_gate_exempt_strategies") is not None
                else (risk_cfg.get("macro_gate_exempt_strategies") if isinstance(risk_cfg, dict) else None)
            )
            from monika.core.risk.sleeve_policy import SLEEVE_POLICIES

            p_strat_norm = p_strat.lower()
            default_exempt = frozenset(
                p.strategy_id for p in SLEEVE_POLICIES.values() if p.macro_regime_gate_exempt
            ) | frozenset({"gap_fade", "asia_brk_metals", "cta_d1_trend", MACRO_COUNCIL_SLOT})
            exempt_strategies: set[str] = set(default_exempt)
            if raw_exempt is not None:
                exempt_strategies.update(str(s).strip().lower() for s in raw_exempt if str(s).strip())
            if p_strat_norm and p_strat_norm in exempt_strategies:
                return True, f"Macro gate exempt for strategy {p_strat}"

            repo = self._resolve_risk_provider(session)
            if repo is None:
                return False, "macro_regime_check_failed: RiskDataProvider unavailable"
            macro_inputs = await repo.get_macro_regime_inputs(eod_cutoff=eod_cutoff, session=session)
            raw_dxy = macro_inputs.get("dxy_val")
            dxy_val = float(raw_dxy) if raw_dxy is not None else float("nan")
            real_yield_val = macro_inputs.get("real_yield_val")
            nominal_yield_val = macro_inputs.get("nominal_yield_val")

            dr_pos = getattr(proposal, "dealing_range_pos", None) or (
                proposal.get("dealing_range_pos") if isinstance(proposal, dict) else None
            )
            tech_bias = getattr(proposal, "technical_bias", None) or (
                proposal.get("technical_bias") if isinstance(proposal, dict) else None
            )
            conf_score = getattr(proposal, "confluence_score", None) or (
                proposal.get("confluence_score") if isinstance(proposal, dict) else None
            )
            macro_override = bool(
                getattr(proposal, "macro_catalyst_override", False)
                or (proposal.get("macro_catalyst_override") if isinstance(proposal, dict) else False)
            )

            return RegimeClassifier.is_trade_allowed(
                symbol=symbol,
                direction=direction,
                dxy=dxy_val,
                us10y_yield=(real_yield_val if real_yield_val is not None else nominal_yield_val),
                dealing_range_pos=dr_pos,
                technical_bias=tech_bias,
                confluence_score=conf_score,
                macro_catalyst_override=macro_override,
                real_yield=real_yield_val,
                nominal_yield=nominal_yield_val,
            )
        except Exception as e:
            logger.warning(f"Macro regime check error: {e}")
            return False, f"macro_regime_check_failed: {e}"

    async def check_vpin_toxicity(
        self,
        session: Any,
        symbol: str,
        as_of: datetime | None = None,
        is_backtest: bool = False,
        is_paper: bool = False,
    ) -> tuple[bool, str]:
        """Check VPIN order flow toxicity for high-volatility assets (BTCUSD, XAUUSD)."""
        if is_backtest and as_of is None:
            return True, "vpin_check_backtest_exempt"
        try:
            from monika.domain.indicators.microstructure import VPIN_SYMBOLS

            if canonical_symbol(symbol) not in VPIN_SYMBOLS:
                return True, f"{symbol} exempt from VPIN check"

            repo = self._resolve_risk_provider(session)
            if repo is None:
                return False, "vpin_check_failed: RiskDataProvider unavailable"
            raw_vpin = await repo.get_latest_vpin(symbol=symbol, as_of=as_of, session=session)
            if raw_vpin is not None:
                vpin_val = float(raw_vpin)
                if not math.isfinite(vpin_val):
                    return False, f"VPIN toxicity value is non-finite ({raw_vpin!r}) (fail-closed)"
                if vpin_val > 0.75:
                    return (
                        False,
                        f"VPIN order flow toxicity {vpin_val:.2f} > 0.75 threshold (adverse selection risk high)",
                    )
                return True, f"VPIN={vpin_val} (clean flow)"
            if is_paper or is_backtest:
                return True, "VPIN check skipped (paper/backtest no snapshot)"
            return False, f"liquidity_unavailable: ORDER_FLOW_SNAPSHOT missing for {symbol} in live mode"
        except Exception as e:
            logger.warning(f"VPIN toxicity check error: {e}")
            return False, f"vpin_check_failed: {e}"

    async def check_adv_liquidity(
        self,
        session: Any,
        symbol: str,
        sizing: SizingResult,
        as_of: datetime | None = None,
        is_backtest: bool = False,
    ) -> tuple[bool, str]:
        """Subsystem 5: ADV (Average Daily Volume) liquidity floor."""
        now = as_of or clock.now()
        if now.tzinfo is None:
            now = now.replace(tzinfo=UTC)

        sym_clean = canonical_symbol(symbol)
        is_crypto_24_7 = sym_clean in ("BTCUSD", "ETHUSD", "SOLUSD") or any(
            k in sym_clean for k in ("BTC", "ETH", "SOL")
        )
        ny_now = now.astimezone(NY_TZ)
        in_ny_rollover = (ny_now.hour == 16 and ny_now.minute >= 55) or (ny_now.hour == 17 and ny_now.minute <= 15)
        in_utc_rollover = (now.hour == 21 and now.minute >= 55) or (now.hour == 22 and now.minute <= 15)
        if not is_crypto_24_7 and (in_ny_rollover or in_utc_rollover):
            if sizing.recommended_lots > 0.5:
                return (
                    False,
                    f"Illiquid rollover window (16:55-17:15 NY / 21:55-22:15 UTC): lots={sizing.recommended_lots} exceeds 0.5 lot ceiling",
                )

        try:
            cutoff = now - timedelta(days=30)
            repo = self._resolve_risk_provider(session)
            if repo is None:
                if not is_backtest:
                    return False, "ADV liquidity check failed: RiskDataProvider unavailable (fail-closed)"
                return True, "ADV liquidity skipped (backtest)"
            rows = await repo.get_daily_ohlcv_volumes(symbol=symbol, since=cutoff, limit=20, as_of=now, session=session)
            effective_is_paper = self._resolve_is_paper(None)
            if not rows or len(rows) < 5:
                if not is_backtest and not effective_is_paper:
                    return (
                        False,
                        f"Insufficient D1 ADV history ({len(rows) if rows else 0} < 5 bars) for {symbol} live trade (fail-closed)",
                    )
            if rows and len(rows) >= 5:
                valid_vols = [float(v) for v in rows if v is not None and math.isfinite(float(v)) and float(v) >= 0]
                if len(valid_vols) < 5:
                    return False, f"Insufficient finite ADV volume rows for {symbol} (fail-closed)"
                adv = float(sum(valid_vols)) / len(valid_vols)
                from monika.domain.market.instrument_identity import is_equity_cfd_symbol, strip_broker_affixes

                if not math.isfinite(adv) or adv <= 0:
                    is_cfd_equity_or_idx = (
                        is_equity_cfd_symbol(symbol) or strip_broker_affixes(symbol) in GLOBAL_ZERO_VOL_INDICES
                    )
                    if adv == 0 and is_cfd_equity_or_idx:
                        mt5_c = getattr(self._host(), "_mt5", None)
                        if mt5_c is not None and hasattr(mt5_c, "get_spread"):
                            async with asyncio.timeout(5.0):
                                sp_info = await mt5_c.get_spread(symbol)
                            if isinstance(sp_info, dict):
                                bid = float(sp_info.get("bid", 0.0) or 0.0)
                                ask = float(sp_info.get("ask", 0.0) or 0.0)
                                cost = float(sp_info.get("spread_cost", 0.0) or max(0.0, ask - bid))
                                mid = (bid + ask) / 2.0 if (bid > 0 and ask > 0) else 0.0
                                if mid > 0 and (cost / mid) <= 0.0015:
                                    return True, f"ADV CFD zero-volume validated via tight spread ({cost / mid:.4%})"
                                if mid > 0:
                                    return False, f"Equity/Index CFD spread {cost / mid:.4%} > 0.15% liquidity ceiling"
                        return True, f"ADV CFD zero-volume accepted for {symbol}"
                    return False, f"Non-finite or invalid ADV volume calculated for {symbol}: {adv}"
                proposed_volume = sizing.recommended_lots
                unit_label = "lots"
                if is_equity_cfd_symbol(symbol):
                    from monika.domain.risk.instruments.instruments import get_instrument_spec

                    spec = get_instrument_spec(symbol)
                    contract_sz = float(getattr(spec, "contract_size", 100.0) or 100.0) if spec else 100.0
                    proposed_volume = sizing.recommended_lots * contract_sz
                    unit_label = "shares"
                if not math.isfinite(proposed_volume) or proposed_volume <= 0:
                    return False, f"Non-finite or invalid proposed ADV volume for {symbol}: {proposed_volume}"
                if proposed_volume > (adv * 0.01):
                    return (
                        False,
                        f"Proposed volume {proposed_volume:.2f} {unit_label} ({sizing.recommended_lots} lots) exceeds 1.0% of 20-day ADV ({adv:.0f} units)",
                    )
        except Exception as e:
            logger.error(f"[{symbol}] ADV calculation failed: {e}")
            if not is_backtest:
                return False, f"ADV liquidity evaluation failed (fail-closed): {e}"

        return True, "ADV liquidity floor satisfied"

    # Backward-compatible aliases (until R5.4)
    _check_data_freshness = check_data_freshness
    _check_flash_crash_cooldown = check_flash_crash_cooldown
    _check_vix_threshold = check_vix_threshold
    _check_rollover_window = check_rollover_window
    _check_news_window = check_news_window
    _check_schmitt_regime = check_schmitt_regime
    _check_macro_regime = check_macro_regime
    _check_vpin_toxicity = check_vpin_toxicity
    _check_adv_liquidity = check_adv_liquidity


RiskMarketChecksMixin = RiskMarketChecks

__all__ = ["RiskMarketChecks", "RiskMarketChecksMixin"]
