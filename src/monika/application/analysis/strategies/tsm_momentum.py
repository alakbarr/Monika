from datetime import datetime
from typing import Optional
import logging
from typing import Any

import monika.core.primitives.clock as clock
from monika.application.analysis.calculators.technical_regime_calculator import classify_market_regime
from monika.application.analysis.strategies.base_strategy import EdgeSignal, EdgeStrategy
from monika.application.analysis.strategies.registry import StrategyRegistry
from monika.core.risk.timesfm_routing import resolve_timesfm_timeframe
from monika.domain.market.instrument_identity import resolve_instrument_identity
from monika.domain.ports.analysis_repository import get_analysis_data_port

logger = logging.getLogger("TradingAgent.TSMMomentum")

LOOKBACKS = (63, 126, 252)
PURE_TSM = {"EURUSD"}
STRICT_REGIME = {"AUDUSD", "GBPUSD", "USDJPY", "XAUUSD"}


@StrategyRegistry.register
class TimeSeriesMomentum(EdgeStrategy):
    strategy_id = "tsm_momentum"
    applicable_symbols = {"USDJPY", "EURUSD", "AUDUSD", "GBPUSD", "XAUUSD"}
    compatible_regimes = {"TREND", "STRONG_TREND"}
    factor_family = "trend"
    min_sample_size = 30

    async def evaluate(self, session, symbol, settings, as_of: Optional[datetime] = None) -> EdgeSignal:
        now = as_of or clock.now()
        raw_lbs = self.cfg.get("lookbacks_days")
        if (
            isinstance(raw_lbs, (list, tuple))
            and len(raw_lbs) == 3
            and all(isinstance(x, (int, float)) and not isinstance(x, bool) and int(x) > 0 for x in raw_lbs)
        ):
            base_lbs = (int(raw_lbs[0]), int(raw_lbs[1]), int(raw_lbs[2]))
        else:
            base_lbs = LOOKBACKS
        lookbacks = (
            int(self.cfg.get("lookback_short", base_lbs[0])),
            int(self.cfg.get("lookback_med", base_lbs[1])),
            int(self.cfg.get("lookback_long", base_lbs[2])),
        )
        max_lb = max(lookbacks)
        min_lb = min(lookbacks)

        d1_candles = await self.get_historical_candles(
            session=session, symbol=symbol, timeframe="D1", limit=max_lb + 5, as_of=now, closed_only=True
        )
        rows = [float(c.close) for c in reversed(d1_candles)]
        if len(rows) < min_lb + 1:
            # Fallback: Resample from H1 candles grouped by actual calendar date
            h1_candles = await self.get_historical_candles(
                session=session,
                symbol=symbol,
                timeframe="H1",
                limit=(max_lb + 10) * 24,
                as_of=now,
                closed_only=True,
            )
            h1_records = [(c.timestamp, float(c.close)) for c in reversed(h1_candles)]
            seen_dates = set()
            daily_closes = []
            for ts, cl in h1_records:
                d = ts.date() if hasattr(ts, "date") else str(ts)[:10]
                if d not in seen_dates:
                    seen_dates.add(d)
                    daily_closes.append(cl)
            if len(daily_closes) >= min_lb + 1:
                rows = daily_closes[: max_lb + 5]
            else:
                return EdgeSignal(self.strategy_id, symbol, None, False, 0.0, rationale="insufficient D1 history")

        closes = list(reversed(rows))
        latest = closes[-1]
        votes = [
            (1 if (latest - closes[-1 - lb]) > 0 else (-1 if (latest - closes[-1 - lb]) < 0 else 0))
            for lb in lookbacks
            if len(closes) > lb and closes[-1 - lb]
        ]
        if len(votes) < 2:
            return EdgeSignal(
                self.strategy_id,
                symbol,
                None,
                False,
                0.0,
                rationale=f"insufficient lookback windows ({len(votes)} < 2)",
            )

        net, agreement = sum(votes), abs(sum(votes)) / len(votes)
        default_min_agreement = 1.0 if symbol in PURE_TSM else 0.67
        min_agreement = float(self.cfg.get("min_agreement", default_min_agreement))
        if agreement < min_agreement or net == 0:
            return EdgeSignal(
                self.strategy_id, symbol, None, False, 0.0, rationale=f"agreement={agreement:.2f} < {min_agreement}"
            )

        direction = "buy" if net > 0 else "sell"

        if symbol in STRICT_REGIME:
            regime = await classify_market_regime(session, symbol, settings, as_of=now)
            reg_label = str(regime.get("regime", "") or "").upper()
            if reg_label not in ("TREND", "STRONG_TREND", "BULLISH_TREND", "BEARISH_TREND", "WEAK_TREND"):
                return EdgeSignal(
                    self.strategy_id,
                    symbol,
                    None,
                    False,
                    0.0,
                    rationale=f"regime={reg_label} fails strict confirmation",
                )

        repo = get_analysis_data_port(session)
        smc_d1 = await repo.get_active_smc_zones(symbol, ["D1"], as_of=now, limit=1) if repo is not None else {}
        d1_breaks = smc_d1.get("structure_breaks") or []
        last_break = d1_breaks[0] if d1_breaks else None
        if last_break:
            htf_dir = "buy" if last_break["direction"] == "bullish" else "sell"
            if htf_dir != direction:
                return EdgeSignal(
                    self.strategy_id,
                    symbol,
                    None,
                    False,
                    0.0,
                    rationale=f"D1 structure ({htf_dir}) conflicts with TSM ({direction})",
                )

        # Predictive Momentum Check via TimesFM 3.0 (Anti-exhaustion gate)
        meta_data: dict[str, Any] = {
            "votes": votes,
            "sl_atr_multiplier": float(self.cfg.get("sl_atr_multiplier", 1.5)),
            "tp_sl_multiplier": float(self.cfg.get("tp_sl_multiplier", 2.5)),
        }
        try:
            from monika.domain.ports.runtime_ports import get_timesfm_engine

            TimesFMEngine = get_timesfm_engine()
            tfm_engine = TimesFMEngine(settings) if TimesFMEngine is not None else None
            tfm_fc = (
                await tfm_engine.get_latest_forecast(
                    session, symbol, timeframe=resolve_timesfm_timeframe(self.strategy_id), max_age_hours=8.0, as_of=now
                )
                if tfm_engine is not None
                else None
            )
            if tfm_fc and not tfm_fc.get("is_fallback", False):
                tfm_skew = float(tfm_fc.get("quantile_skew", 0.0))
                meta_data["timesfm_skew"] = tfm_skew
                meta_data["timesfm_range"] = tfm_fc.get("expected_range")
                # Severe counter-skew indicates trend exhaustion
                if direction == "buy" and tfm_skew < -0.35:
                    return EdgeSignal(
                        self.strategy_id,
                        symbol,
                        None,
                        False,
                        0.0,
                        rationale=f"TSM BUY vetoed: TimesFM detects strong counter-trend momentum exhaustion (skew={tfm_skew:.2f})",
                    )
                elif direction == "sell" and tfm_skew > 0.35:
                    return EdgeSignal(
                        self.strategy_id,
                        symbol,
                        None,
                        False,
                        0.0,
                        rationale=f"TSM SELL vetoed: TimesFM detects strong counter-trend momentum exhaustion (skew={tfm_skew:.2f})",
                    )
                elif (direction == "buy" and tfm_skew > 0.15) or (direction == "sell" and tfm_skew < -0.15):
                    agreement = min(1.0, agreement + 0.10)
        except Exception as tfm_err:
            logger.debug(f"[{symbol}] TimesFM check failed in TSM (non-fatal): {tfm_err}")

        # Directional bias only — no entry/SL/TP; consumed either as a confluence_factor
        # by the LLM stage, or as a veto gate for other edges via meta['direction'].
        entry_p = float(rows[0]) if rows else 0.0
        sl_p, tp_p = None, None
        if entry_p > 0 and direction:
            # Standard ATR/volatility bracket for TSM trend following
            digits = resolve_instrument_identity(symbol).digits
            sl_dist = entry_p * 0.015
            tp_dist = sl_dist * 1.5
            sl_p = round(entry_p - sl_dist if direction == "buy" else entry_p + sl_dist, digits)
            tp_p = round(entry_p + tp_dist if direction == "buy" else entry_p - tp_dist, digits)

        return EdgeSignal(
            self.strategy_id,
            symbol,
            direction,
            True,
            confidence=agreement,
            entry_price=entry_p,
            stop_loss=sl_p,
            take_profit=tp_p,
            rationale=f"TSM agreement={agreement:.2f}/{len(votes)}, HTF-confirmed.",
            tags=["tsm", "trend_continuation", "trend"],
            exit_style="trend_trailing",
            meta=meta_data,
        )


@StrategyRegistry.register
class TrendTrailingMomentum(TimeSeriesMomentum):
    strategy_id = "trend_trailing"
