# ==============================================================================
# File: domain/risk/evaluators/market_checks.py
# ==============================================================================

"""
Data freshness, VIX volatility, news window, rollover, and microstructure checks for RiskGate.
"""

from __future__ import annotations

import json
import logging
import math
import zoneinfo
from datetime import datetime, timedelta, timezone, UTC
from typing import TYPE_CHECKING, Any, Dict, List, Optional, Tuple

import monika.core.primitives.clock as clock
from monika.domain.macro.regime_classifier import RegimeClassifier
from monika.domain.market.currency_utils import get_symbol_currencies
from monika.domain.market.instrument_identity import canonical_symbol
from monika.domain.market.session_info import assess_ny_weekend_gap_window
from monika.domain.risk.evaluators.base import _RiskGateMixinBase, bind_module_models, resolve_model
from monika.domain.risk.position_sizing import SizingResult

Position: Any = resolve_model("Position")
EconomicCalendar: Any = resolve_model("EconomicCalendar")
PriceOHLCV: Any = resolve_model("PriceOHLCV")
VIXData: Any = resolve_model("VIXData")
UserPreference: Any = resolve_model("UserPreference")
TechnicalIndicator: Any = resolve_model("TechnicalIndicator")
SystemConfig: Any = resolve_model("SystemConfig")
DXYData: Any = resolve_model("DXYData")
TreasuryYield: Any = resolve_model("TreasuryYield")

bind_module_models(
    globals(),
    (
        "Position",
        "EconomicCalendar",
        "PriceOHLCV",
        "VIXData",
        "UserPreference",
        "TechnicalIndicator",
        "SystemConfig",
        "DXYData",
        "TreasuryYield",
    ),
)

logger = logging.getLogger("TradingAgent.RiskGate")


class RiskMarketChecksMixin(_RiskGateMixinBase):
    """Market condition, VIX, news event, and liquidity risk validation mixin."""

    async def _check_data_freshness(
        self, session: Any, symbol: str, as_of: datetime | None = None, is_backtest: bool = False
    ) -> tuple[bool, str]:
        """Tolak order jika data pasar (OHLCV/Indikator) basi atau tidak segar (hard gate)."""
        if is_backtest:
            return True, "backtest_freshness_ok"
        try:
            from monika.domain.risk.ports import get_default_data_freshness_validator

            validate_data_freshness = get_default_data_freshness_validator()
            if validate_data_freshness is None:
                return False, "data_freshness_validator_not_configured"

            tfs = (
                self.settings.get("trading", {}).get("timeframes", ["M15", "H1", "H4", "D1"])
                if isinstance(self.settings, dict)
                else ["M15", "H1", "H4", "D1"]
            )
            freshness = await validate_data_freshness(session, [symbol], tfs)
            if not freshness.get("ready", False):
                errors = "; ".join(freshness.get("errors", []))
                return False, f"Stale market data: {errors}"
            return True, "data_freshness_ok"
        except Exception as e:
            logger.warning(f"Data freshness check error for {symbol}: {e}")
            return False, f"Data freshness check failed: {e}"

    async def _check_flash_crash_cooldown(self, symbol: str) -> tuple[bool, str]:
        """Pastikan simbol tidak sedang dalam status karantina Flash Crash circuit breaker."""
        if self.flash_crash_detector and self.flash_crash_detector.is_symbol_blocked(symbol):
            return False, f"Symbol {symbol} is in cooldown after Flash Crash circuit breaker trigger."
        return True, "flash_crash_not_active"

    async def _check_vix_threshold(
        self, session: Any, as_of: datetime | None = None, is_backtest: bool = False
    ) -> tuple[bool, str]:
        """Block new positions when VIX exceeds the configured pause threshold."""
        if is_backtest:
            return True, "vix_threshold_backtest_ok"
        from sqlalchemy import select

        risk_cfg = self.settings.get("trading", {}).get("risk", {})
        vix_thresholds = risk_cfg.get("vix_thresholds", {})
        pause_threshold = float(vix_thresholds.get("pause", 30))
        defensive_threshold = float(vix_thresholds.get("defensive", 25.0))

        now = as_of or clock.now()
        vix_row = (
            await session.execute(select(VIXData).where(VIXData.date <= now).order_by(VIXData.date.desc()).limit(1))
        ).scalar_one_or_none()

        vix_close = defensive_threshold  # Fail-safe default (defensive volatility)
        effective_is_paper = self._resolve_is_paper(None)
        if vix_row is None:
            if not effective_is_paper and not is_backtest:
                return False, "VIX volatility data unavailable in database for live trade (fail-closed)"
            vix_age_days = 0
            vix_str_info = f"defaulting to {defensive_threshold} (Defensive Fail-Safe)"
        else:
            try:
                vix_close = float(vix_row.close)
            except TypeError, ValueError:
                vix_close = float("nan")
            if not math.isfinite(vix_close) or vix_close <= 0:
                if not effective_is_paper and not is_backtest:
                    return False, f"VIX volatility value is invalid/non-finite ({vix_row.close!r}) for live trade"
                vix_close = defensive_threshold
            now_dt = now if (hasattr(now, "tzinfo") and now.tzinfo) else now.replace(tzinfo=UTC)
            row_dt = (
                vix_row.date
                if (hasattr(vix_row.date, "tzinfo") and vix_row.date.tzinfo)
                else vix_row.date.replace(tzinfo=UTC)
            )
            vix_age_days = (now_dt - row_dt).total_seconds() / 86400
            vix_str_info = f"{vix_age_days:.1f} days old"

        if vix_row is not None and vix_age_days > 3.0:
            # Check if it's weekend or Monday before US close (vix_age_days up to 4.5 is normal for Friday close)
            is_weekend_or_monday = now.weekday() in (5, 6, 0)
            if is_weekend_or_monday and vix_age_days <= 4.5:
                vix_str_info += " (weekend/Monday expected delay)"
            else:
                # Fail-safe: if VIX is too stale, assume defensive risk
                vix_close = defensive_threshold
                vix_str_info += f" (stale -> defaulting to {defensive_threshold})"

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
        weekend_cfg = self.settings.get("trading", {}).get("weekend_management", {})
        exempted = weekend_cfg.get("exempted_symbols", ["BTCUSD", "ETHUSD", "SOLUSD"])
        gap_hours = int(weekend_cfg.get("gap_protection_hours", 2))

        sym_clean = canonical_symbol(symbol)
        exempt_norm = {canonical_symbol(s) for s in exempted}
        if sym_clean in exempt_norm or any(ex in sym_clean for ex in ("BTC", "ETH", "SOL")):
            return True, f"{symbol} is exempted (24/7)"

        now = as_of or clock.now()
        return assess_ny_weekend_gap_window(now, gap_protection_hours=gap_hours)

    async def _check_rollover_window(self, symbol: str, as_of: datetime | None = None) -> tuple[bool, str]:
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

            # Daily rollover window: 5 menit sebelum (-300s) hingga 30 menit sesudah (+1800s) 17:00 NY Close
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

    async def _check_news_window(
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
        window = timedelta(minutes=self.news_window_minutes)

        from sqlalchemy import func, select

        # 1. Check calendar data freshness via SystemConfig metadata first
        latest_calendar_fetch: datetime | None = None
        try:
            latest_fetch_cfg = (
                await session.execute(select(SystemConfig).where(SystemConfig.key == "last_calendar_fetch_at"))
            ).scalar_one_or_none()
            if latest_fetch_cfg and latest_fetch_cfg.value:
                dt = datetime.fromisoformat(latest_fetch_cfg.value)
                if dt.tzinfo is None:
                    dt = dt.replace(tzinfo=UTC)
                latest_calendar_fetch = dt
        except Exception as e:
            logger.debug(f"Could not read last_calendar_fetch_at from SystemConfig: {e}")

        # Fallback to MAX(EconomicCalendar.fetched_at)
        if latest_calendar_fetch is None:
            max_fetched = (
                await session.execute(
                    select(func.max(EconomicCalendar.fetched_at)).where(EconomicCalendar.fetched_at <= now)
                )
            ).scalar_one_or_none()
            if max_fetched is not None:
                if max_fetched.tzinfo is None:
                    max_fetched = max_fetched.replace(tzinfo=UTC)
                latest_calendar_fetch = max_fetched

        # Check if any calendar rows exist in DB at all
        total_events = (
            await session.execute(select(func.count(EconomicCalendar.id)).where(EconomicCalendar.fetched_at <= now))
        ).scalar_one_or_none() or 0

        if total_events == 0 and latest_calendar_fetch is None:
            if is_paper:
                logger.warning(
                    "No economic calendar data exists in database. "
                    "Degraded mode: proceeding with warning instead of hard-block."
                )
                return True, "economic_calendar_empty_warning_pass"
            logger.error("No economic calendar data in database for live trade. Hard block.")
            return False, "economic_calendar_unavailable_blocked"

        calendar_age_hours = (now - latest_calendar_fetch).total_seconds() / 3600 if latest_calendar_fetch else 999.0

        # Check future coverage in DB (events within [-1h, +12h])
        future_coverage = (
            await session.execute(
                select(EconomicCalendar.id)
                .where(EconomicCalendar.event_time >= now - timedelta(hours=1))
                .where(EconomicCalendar.event_time <= now + timedelta(hours=12))
                .limit(1)
            )
        ).scalar_one_or_none()

        stale_warning = ""
        # Weekend crypto awareness: Macro economic calendars do not release scheduled news on weekends.
        # If symbol is 24/7 crypto, it is the weekend (Sat/Sun UTC), and future coverage exists for the upcoming week,
        # allow up to 60.0h calendar age.
        is_crypto_weekend = False
        weekend_cfg = self.settings.get("trading", {}).get("weekend_management", {})
        exempted_symbols = weekend_cfg.get("exempted_symbols", ["BTCUSD", "ETHUSD", "SOLUSD"])
        sym_clean = canonical_symbol(symbol)
        exempt_norm = {canonical_symbol(s) for s in exempted_symbols}
        is_exempt = sym_clean in exempt_norm or any(c in sym_clean for c in ("BTC", "ETH", "SOL", "CRYPTO"))
        if is_exempt and now.weekday() in (5, 6) and future_coverage is not None:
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

        # Check user-defined blacklisted events from UserPreference
        try:
            pref_stmt = select(UserPreference).where(
                UserPreference.is_active == True,
                (UserPreference.category == "event_blacklist") | (UserPreference.key == "event_blacklist"),
            )
            blacklists = (await session.execute(pref_stmt)).scalars().all()
            user_blacklisted_terms = []
            for pref in blacklists:
                try:
                    data = json.loads(pref.value_json)
                    if isinstance(data, list):
                        user_blacklisted_terms.extend([str(x).upper() for x in data])
                    elif isinstance(data, str):
                        user_blacklisted_terms.append(data.upper())
                except Exception:
                    if pref.value_json:
                        user_blacklisted_terms.append(str(pref.value_json).upper())

            if user_blacklisted_terms:
                user_blocked = (
                    (
                        await session.execute(
                            select(EconomicCalendar)
                            .where(EconomicCalendar.currency.in_(list(currencies)))
                            .where(EconomicCalendar.event_time >= now - window)
                            .where(EconomicCalendar.event_time <= now + window)
                        )
                    )
                    .scalars()
                    .all()
                )
                for ev in user_blocked:
                    if not ev.event_time:
                        continue
                    ev_time = ev.event_time if (ev.event_time.tzinfo is not None) else ev.event_time.replace(tzinfo=UTC)
                    ev_name_upper = (ev.event_name or "").upper()
                    if any(term in ev_name_upper for term in user_blacklisted_terms):
                        delta = abs((ev_time - now).total_seconds() / 60)
                        return False, (
                            f"Event blacklisted by user preference: '{ev.event_name}' "
                            f"({ev.currency}) at {ev.event_time.strftime('%H:%M UTC')} "
                            f"(~{delta:.0f}min away, window={self.news_window_minutes}min)"
                            f"{stale_warning}"
                        )
        except Exception as e:
            logger.debug(f"[RiskGate] UserPreference blacklist check error: {e}")

        # Check for actual upcoming high-impact events
        upcoming = (
            await session.execute(
                select(EconomicCalendar)
                .where(EconomicCalendar.impact.in_(["high", "High", "HIGH"]))
                .where(EconomicCalendar.currency.in_(list(currencies)))
                .where(EconomicCalendar.event_time >= now - window)
                .where(EconomicCalendar.event_time <= now + window)
                .limit(1)
            )
        ).scalar_one_or_none()

        if upcoming is not None and upcoming.event_time is not None:
            up_time = (
                upcoming.event_time
                if (upcoming.event_time.tzinfo is not None)
                else upcoming.event_time.replace(tzinfo=UTC)
            )
            delta = abs((up_time - now).total_seconds() / 60)
            return False, (
                f"High-impact event within news window: '{upcoming.event_name}' "
                f"({upcoming.currency}) at {upcoming.event_time.strftime('%H:%M UTC')} "
                f"(~{delta:.0f}min away, window={self.news_window_minutes}min)"
                f"{stale_warning}"
            )

        return True, f"no high-impact events in window{stale_warning}"

    async def _check_schmitt_regime(
        self,
        session: Any,
        symbol: str,
        simulated_positions: list | None = None,
        is_backtest: bool = False,
        is_paper: bool | None = None,
    ) -> tuple[bool, str]:
        """
        Check systemic correlation regime via Schmitt trigger.
        In FUSED regime: market contagion is high, cap concurrent positions to 2.
        """
        if is_backtest:
            return True, "schmitt_regime_backtest_exempt"
        try:
            from sqlalchemy import func, select
            from monika.domain.indicators.regime_detector import RegimeState, get_schmitt_regime_detector
            from monika.domain.market.instrument_identity import is_equity_cfd_symbol

            if is_equity_cfd_symbol(symbol) and bool(
                self.settings.get("trading", {}).get("risk", {}).get("slot_decay_weights")
            ):
                return True, f"{symbol} slot-decay equity portfolio exempt from Schmitt FUSED cap"

            detector = get_schmitt_regime_detector()
            if detector.state == RegimeState.FUSED:
                pos_stmt = select(func.count(Position.id)).where(Position.status == "open")
                if is_paper is not None:
                    pos_stmt = pos_stmt.where(Position.is_paper == is_paper)
                open_count = (await session.execute(pos_stmt)).scalar_one_or_none() or 0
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

    async def _check_macro_regime(
        self,
        session: Any,
        symbol: str,
        direction: str,
        as_of: datetime | None = None,
        is_backtest: bool = False,
        proposal: Any = None,
    ) -> tuple[bool, str]:
        """
        Deterministic Macro Regime & Sovereign Flow admissibility (RegimeClassifier).
        Blocks BUY orders on commodities (XAU, XTI, XBR) and crypto (BTC) when DXY >= 101.0
        or US 10Y Real Yields >= 1.50%.
        """
        try:
            from sqlalchemy import select

            dxy_cls = DXYData or resolve_model("DXYData")
            yield_cls = TreasuryYield or resolve_model("TreasuryYield")

            eff_now = as_of or clock.now()
            eod_cutoff = clock.get_eod_cutoff(eff_now)

            dxy_val = 100.0
            if dxy_cls is not None:
                dxy_stmt = select(dxy_cls).where(dxy_cls.date <= eod_cutoff).order_by(dxy_cls.date.desc()).limit(1)
                dxy_row = (await session.execute(dxy_stmt)).scalar_one_or_none()
                if dxy_row and getattr(dxy_row, "close", None) is not None:
                    dxy_val = float(dxy_row.close)

            real_yield_val: Optional[float] = None
            nominal_yield_val: Optional[float] = None
            if yield_cls is not None:
                for tenor in ("10Y_REAL", "10Y"):
                    yield_stmt = (
                        select(yield_cls)
                        .where(yield_cls.tenor == tenor)
                        .where(yield_cls.date <= eod_cutoff)
                        .order_by(yield_cls.date.desc())
                        .limit(1)
                    )
                    yield_row = (await session.execute(yield_stmt)).scalar_one_or_none()
                    if yield_row and getattr(yield_row, "yield_percent", None) is not None:
                        val = float(yield_row.yield_percent)
                        if tenor == "10Y_REAL":
                            real_yield_val = val
                            break
                        else:
                            nominal_yield_val = val
                            break

            dr_pos = getattr(proposal, "dealing_range_pos", None) or (
                proposal.get("dealing_range_pos") if isinstance(proposal, dict) else None
            )
            tech_bias = getattr(proposal, "technical_bias", None) or (
                proposal.get("technical_bias") if isinstance(proposal, dict) else None
            )
            conf_score = getattr(proposal, "confluence_score", None) or (
                proposal.get("confluence_score") if isinstance(proposal, dict) else None
            )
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
            macro_gate_exempt = bool(
                getattr(proposal, "macro_gate_exempt", False)
                or p_meta.get("macro_gate_exempt")
                or p_tmeta.get("macro_gate_exempt")
                or (proposal.get("macro_gate_exempt") if isinstance(proposal, dict) else False)
                or p_strat
                in (
                    "connors_rsi2_equity",
                    "asia_brk_metals",
                    "metals_donchian_trend",
                    "london_gold_breakout",
                )
            )
            macro_override = bool(
                getattr(proposal, "macro_catalyst_override", False)
                or (proposal.get("macro_catalyst_override") if isinstance(proposal, dict) else False)
                or macro_gate_exempt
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

    async def _check_vpin_toxicity(
        self,
        session: Any,
        symbol: str,
        as_of: datetime | None = None,
        is_backtest: bool = False,
        is_paper: bool = False,
    ) -> tuple[bool, str]:
        """
        Check VPIN order flow toxicity for high-volatility assets (BTCUSD, XAUUSD).
        Blocks entry if VPIN > 0.75 (toxic informed order flow).
        """
        if is_backtest and as_of is None:
            return True, "vpin_check_backtest_exempt"
        try:
            from sqlalchemy import select
            from monika.domain.indicators.microstructure import VPIN_SYMBOLS

            if canonical_symbol(symbol) not in VPIN_SYMBOLS:
                return True, f"{symbol} exempt from VPIN check"

            stmt = (
                select(TechnicalIndicator)
                .where(TechnicalIndicator.symbol == symbol)
                .where(TechnicalIndicator.indicator_name == "ORDER_FLOW_SNAPSHOT")
            )
            if as_of is not None:
                stmt = stmt.where(TechnicalIndicator.timestamp <= as_of)
            row = (
                await session.execute(stmt.order_by(TechnicalIndicator.timestamp.desc()).limit(1))
            ).scalar_one_or_none()

            if row and row.value_json:
                data = json.loads(row.value_json)
                raw_vpin = data.get("vpin")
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

    async def _check_adv_liquidity(
        self,
        session: Any,
        symbol: str,
        sizing: SizingResult,
        as_of: datetime | None = None,
        is_backtest: bool = False,
    ) -> tuple[bool, str]:
        """
        Subsystem 5: ADV (Average Daily Volume) liquidity floor.
        Blocks orders where proposed lot size exceeds institutional capacity
        (> 1.0% of 20-day Average Daily Volume) or during illiquid rollover windows.
        """
        now = as_of or clock.now()
        hour = now.hour
        # Illiquid daily rollover gap (21:55 - 22:15 UTC): wide spreads and empty books
        if (hour == 21 and now.minute >= 55) or (hour == 22 and now.minute <= 15):
            if sizing.recommended_lots > 0.5:
                return (
                    False,
                    f"Illiquid rollover window (21:55-22:15 UTC): lots={sizing.recommended_lots} exceeds 0.5 lot ceiling",
                )

        try:
            from sqlalchemy import select

            cutoff = now - timedelta(days=30)
            stmt = (
                select(PriceOHLCV.volume)
                .where(PriceOHLCV.symbol == symbol)
                .where(PriceOHLCV.timeframe.in_(["D1", "D", "1D"]))
                .where(PriceOHLCV.timestamp >= cutoff)
                .order_by(PriceOHLCV.timestamp.desc())
                .limit(20)
            )
            rows = (await session.execute(stmt)).scalars().all()
            if rows and len(rows) >= 5:
                valid_vols = [float(v) for v in rows if v is not None and math.isfinite(float(v)) and float(v) >= 0]
                if len(valid_vols) < 5:
                    return False, f"Insufficient finite ADV volume rows for {symbol} (fail-closed)"
                adv = float(sum(valid_vols)) / len(valid_vols)
                if not math.isfinite(adv) or adv <= 0:
                    from monika.domain.market.instrument_identity import is_equity_cfd_symbol, strip_broker_affixes

                    is_cfd_equity_or_idx = is_equity_cfd_symbol(symbol) or strip_broker_affixes(symbol) == "US500"
                    if adv == 0 and is_cfd_equity_or_idx:
                        mt5_c = getattr(self, "_mt5", None)
                        if mt5_c is not None and hasattr(mt5_c, "get_spread"):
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
                if sizing.recommended_lots > (adv * 0.01):
                    return (
                        False,
                        f"Proposed volume {sizing.recommended_lots} lots exceeds 1.0% of 20-day ADV ({adv:.0f} units)",
                    )
        except Exception as e:
            logger.error(f"[{symbol}] ADV calculation failed: {e}")
            if not is_backtest:
                return False, f"ADV liquidity evaluation failed (fail-closed): {e}"

        return True, "ADV liquidity floor satisfied"


__all__ = ["RiskMarketChecksMixin"]
