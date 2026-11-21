# ==============================================================================
# File: analysis/prefetch/macro_preprocessor.py
# ==============================================================================

"""
Modul Macro Preprocessor.

Melakukan komputasi awal (pre-compute) dan peringkasan data mentah makro (COT, Kejutan Ekonomi, Positioning)
menggunakan model LLM terkonfigurasi. Bertujuan menekan jumlah token input dan mempermudah beban analisis tahap berikutnya.
"""

import collections
import hashlib
import json
import logging
from datetime import datetime, timedelta, timezone
from typing import Any, Dict, List, Optional

from sqlalchemy import func, select
from sqlalchemy.ext.asyncio import AsyncSession

import monika.core.primitives.clock as clock
from monika.infrastructure.database.models import COTReport, EconomicCalendar, SystemConfig, TechnicalIndicator
from monika.infrastructure.providers.llm_factory import get_client_for_task

from monika.application.analysis.prompt.prompt_compiler import PromptCompiler
from monika.domain.market.instrument_identity import COT_CODE_TO_SYMBOL_MAP

logger = logging.getLogger(__name__)

COT_PRECOMPUTE_SYSTEM_PROMPT = """=== MONIKA COT POSITIONING ANALYST ===
You are an institutional macro positioning analyst. Synthesize computed Commitment of Traders (COT) data into concise, high-signal positioning intelligence. Highlight extreme sentiment, crowded positioning, and mean-reversion risks objectively."""

_PREPROCESSOR_CACHE = collections.OrderedDict()
_GEMINI_CACHE = _PREPROCESSOR_CACHE  # Backward compatibility alias
_MAX_CACHE_SIZE = 100

MARKET_CODE_TO_SYMBOL = dict(COT_CODE_TO_SYMBOL_MAP)

SYMBOL_USD_DIRECTION = {
    "XAUUSD": {"bullish": "USD_WEAK", "bearish": "USD_STRONG"},
    "EURUSD": {"bullish": "USD_WEAK", "bearish": "USD_STRONG"},
    "GBPUSD": {"bullish": "USD_WEAK", "bearish": "USD_STRONG"},
    "USDJPY": {"bullish": "USD_STRONG", "bearish": "USD_WEAK"},
    "AUDUSD": {"bullish": "USD_WEAK", "bearish": "USD_STRONG"},
    "USDCAD": {"bullish": "USD_STRONG", "bearish": "USD_WEAK"},
    "USDCHF": {"bullish": "USD_STRONG", "bearish": "USD_WEAK"},
    "XTIUSD": {"bullish": "USD_WEAK", "bearish": "USD_STRONG"},
    "XBRUSD": {"bullish": "USD_WEAK", "bearish": "USD_STRONG"},
    "BTCUSD": {"bullish": "USD_WEAK", "bearish": "USD_STRONG"},
}


import hashlib


def _check_cache(prompt: str) -> Optional[Any]:
    key = hashlib.sha256(prompt.encode("utf-8")).hexdigest()
    if key in _PREPROCESSOR_CACHE:
        ts, result = _PREPROCESSOR_CACHE[key]
        if (datetime.now(timezone.utc) - ts).total_seconds() < 3600:
            _PREPROCESSOR_CACHE.move_to_end(key)
            return result
        else:
            del _PREPROCESSOR_CACHE[key]
    return None


def clear_cache():
    """Clear in-memory preprocessor cache upon breaking news or market shifts."""
    _PREPROCESSOR_CACHE.clear()


def _set_cache(prompt: str, result: Any):
    key = hashlib.sha256(prompt.encode("utf-8")).hexdigest()
    _PREPROCESSOR_CACHE[key] = (datetime.now(timezone.utc), result)
    _PREPROCESSOR_CACHE.move_to_end(key)
    if len(_PREPROCESSOR_CACHE) > _MAX_CACHE_SIZE:
        _PREPROCESSOR_CACHE.popitem(last=False)


def clear_macro_cache():
    """Invalidate all cached macro preprocessor outputs on breaking news."""
    _PREPROCESSOR_CACHE.clear()


class MacroPreprocessor:
    def __init__(self, api_key: Optional[str] = None, settings: Optional[dict] = None):
        self.settings: dict = settings or {}
        # Menggunakan LLMFactory untuk precompute
        self.client = get_client_for_task("cot_precompute", self.settings)
        self.client_low = get_client_for_task("cot_precompute", self.settings)

    async def _validate_cot_signals_against_price(self, session: AsyncSession, cot_signals: dict) -> dict:
        """
        Cross-validate COT interpretation against actual price momentum.

        If COT positioning contradicts 5-day price momentum beyond asset-specific volatility thresholds,
        mark the signal as LOW CONFIDENCE and record divergence details without blocking downstream pipelines.
        """
        from sqlalchemy import select

        from monika.infrastructure.database.models import PriceOHLCV

        validated = dict(cot_signals)
        now_dt = clock.now()

        # Asset-specific 5-day move thresholds (Forex ~0.8%, Commodities ~2.0%, Crypto ~3.5%)
        cfg_thresholds = self.settings.get("ssvp", {}).get("cot_divergence_thresholds", {}) if self.settings else {}
        asset_thresholds = {
            "EURUSD": 0.008,
            "GBPUSD": 0.008,
            "USDJPY": 0.008,
            "AUDUSD": 0.008,
            "USDCAD": 0.008,
            "USDCHF": 0.008,
            "XAUUSD": 0.020,
            "XTIUSD": 0.020,
            "XBRUSD": 0.020,
            "BTCUSD": 0.035,
            "ETHUSD": 0.035,
        }
        if isinstance(cfg_thresholds, dict):
            asset_thresholds.update(cfg_thresholds)
        default_threshold = 0.010

        # Group cot_signals keys by canonical symbol to eliminate duplicate queries and duplicate logs
        symbol_to_keys: dict[str, list[str]] = collections.defaultdict(list)
        for key, signal in cot_signals.items():
            if not isinstance(signal, dict):
                continue
            sym = (
                signal.get("symbol") or MARKET_CODE_TO_SYMBOL.get(key) or (key if key in SYMBOL_USD_DIRECTION else None)
            )
            if sym:
                symbol_to_keys[sym].append(key)

        for symbol, keys in symbol_to_keys.items():
            # Determine canonical pair direction
            pair_direction: Optional[str] = None
            for k in keys:
                sig_obj = cot_signals[k]
                if isinstance(sig_obj, dict) and "pair_signal" in sig_obj:
                    pair_direction = sig_obj["pair_signal"]
                    break
            if not pair_direction and keys:
                first_sig = cot_signals[keys[0]]
                if isinstance(first_sig, dict):
                    pair_direction = first_sig.get("signal", "neutral")
            if not pair_direction:
                pair_direction = "neutral"

            # Get 5-day price direction (anchored to avoid look-ahead)
            bars = (
                (
                    await session.execute(
                        select(PriceOHLCV)
                        .where(PriceOHLCV.symbol == symbol)
                        .where(PriceOHLCV.timeframe == "D1")
                        .where(PriceOHLCV.timestamp <= now_dt)
                        .order_by(PriceOHLCV.timestamp.desc())
                        .limit(5)
                    )
                )
                .scalars()
                .all()
            )

            if len(bars) < 3:
                for k in keys:
                    if isinstance(validated.get(k), dict):
                        validated[k] = {**validated[k], "_confidence": "unverified"}
                continue

            bars = list(reversed(bars))
            price_change_pct = (bars[-1].close - bars[0].close) / bars[0].close
            move_threshold = float(asset_thresholds.get(symbol, default_threshold))

            if abs(price_change_pct) < move_threshold:
                for k in keys:
                    if isinstance(validated.get(k), dict):
                        validated[k] = {
                            **validated[k],
                            "_confidence": "high",
                            "_conflict": False,
                            "_price_change_5d": round(price_change_pct, 4),
                        }
                continue

            price_direction = "bullish" if price_change_pct > 0 else "bearish"

            # Check directional conflict against pair bias
            has_conflict = pair_direction in ("bullish", "bearish") and pair_direction != price_direction

            if has_conflict:
                cot_usd = SYMBOL_USD_DIRECTION.get(symbol, {}).get(pair_direction, "unknown")
                price_usd = SYMBOL_USD_DIRECTION.get(symbol, {}).get(price_direction, "unknown")
                usd_clause = (
                    f" (implies {cot_usd} vs price {price_usd})"
                    if cot_usd != "unknown" and price_usd != "unknown"
                    else ""
                )
                conflict_detail = (
                    f"COT positioning is {pair_direction} but {symbol} 5-day price action "
                    f"is {price_direction} ({price_change_pct:+.2%}){usd_clause}"
                )

                logger.info(
                    f"[MacroPreprocessor] COT divergence for {symbol}: "
                    f"positioning is {pair_direction} but 5-day price change is {price_change_pct:+.2%} ({price_direction}). "
                    f"Marking signal as LOW CONFIDENCE."
                )

                for k in keys:
                    if isinstance(validated.get(k), dict):
                        validated[k] = {
                            **validated[k],
                            "_confidence": "low",
                            "_conflict": True,
                            "_conflict_detail": conflict_detail,
                            "_price_change_5d": round(price_change_pct, 4),
                        }
            else:
                for k in keys:
                    if isinstance(validated.get(k), dict):
                        validated[k] = {
                            **validated[k],
                            "_confidence": "high",
                            "_conflict": False,
                            "_price_change_5d": round(price_change_pct, 4),
                        }

        return validated

    async def _synthesize_cot_narrative(self, cot_signals: dict) -> str:
        """Membuat ringkasan naratif 2-3 kalimat dari data COT terkomputasi."""
        if not cot_signals:
            return ""
        try:
            prompt = (
                f"Computed COT (Commitment of Traders) data:\n{json.dumps(cot_signals, sort_keys=True)}\n\n"
                f"Produce a concise 2-3 sentence summary of current institutional positioning "
                f"across markets, highlighting extreme/overcrowded positions and their implications for reversal risk. "
                f"Do not invent new figures, synthesize strictly from the data above."
            )
            cached = _check_cache(prompt)
            if cached and isinstance(cached, str):
                return cached

            padded_sys = PromptCompiler.compile_role_system_prompt(
                COT_PRECOMPUTE_SYSTEM_PROMPT,
                task_role="cot_precompute",
                client=self.client,
                settings=getattr(self, "settings", None),
                force_anchor_for_capable=True,
            )
            narrative = await self.client.generate_content(
                system_prompt=padded_sys,
                user_message=prompt,
                task_role="cot_precompute",
            )
            if isinstance(narrative, str):
                _set_cache(prompt, narrative)
                return narrative
            return ""
        except Exception as e:
            logger.debug(f"COT narrative synthesis failed (non-fatal): {e}")
            return ""

    async def compute_cot_signals(self, session: AsyncSession) -> dict:
        """Menghitung posisi net COT secara deterministik."""
        from collections import defaultdict

        from sqlalchemy import desc, select

        now_date = clock.now().date()
        q = (
            select(COTReport)
            .where(COTReport.report_date <= now_date)
            .order_by(COTReport.market_code, desc(COTReport.report_date))
        )
        reports = (await session.execute(q)).scalars().all()

        if not reports:
            return {}

        history_by_market = defaultdict(list)
        for r in reports:
            # Ambil hingga 52 minggu (1 tahun) data mingguan untuk rolling percentile standar institusional
            if len(history_by_market[r.market_code]) < 52:
                history_by_market[r.market_code].append(r)

        result = {}
        for m_code, reps in history_by_market.items():
            if not reps:
                continue

            reps.sort(key=lambda x: x.report_date)  # Chronological
            latest = reps[-1]

            asset_mgr_net = latest.asset_mgr_long - latest.asset_mgr_short
            leveraged_net = latest.leveraged_long - latest.leveraged_short

            total_lev = latest.leveraged_long + latest.leveraged_short
            lev_long_pct = (latest.leveraged_long / total_lev * 100) if total_lev > 0 else 50.0

            # 4wk avg (spesifik 4 minggu terakhir)
            recent_4wk = reps[-4:]
            lev_nets_4wk = [r.leveraged_long - r.leveraged_short for r in recent_4wk]
            lev_net_4wk_avg = sum(lev_nets_4wk) / len(lev_nets_4wk)

            # Trends dari 2 minggu terakhir
            if len(lev_nets_4wk) >= 2:
                recent_change = lev_nets_4wk[-1] - lev_nets_4wk[-2]
                if recent_change > 1000:
                    trend = "getting_more_bullish"
                elif recent_change < -1000:
                    trend = "getting_more_bearish"
                else:
                    trend = "flat"
            else:
                recent_change = 0
                trend = "flat"

            trend_strength = min(10, max(1, abs(recent_change) // 2000 + 1)) if len(lev_nets_4wk) >= 2 else 1

            # Rolling Percentile Calculation dihitung dari seluruh histori 52-minggu yang tersedia
            pctile = None
            if len(reps) >= 4:
                try:
                    all_pcts = [
                        (
                            float(r.leveraged_long or 0)
                            / (float(r.leveraged_long or 0) + float(r.leveraged_short or 0) or 1.0)
                            * 100.0
                        )
                        for r in reps
                    ]
                    pctile = round(sum(1 for p in all_pcts if p <= lev_long_pct) / len(all_pcts) * 100.0, 1)
                except Exception:
                    pctile = None

            # Thresholds
            symbol = MARKET_CODE_TO_SYMBOL.get(m_code, "")
            ext_long_th = 85.0
            ext_short_th = 15.0
            if symbol in ("USDJPY", "EURUSD"):
                ext_long_th = 80.0
                ext_short_th = 20.0

            flag = "none"
            if (pctile is not None and pctile >= 90.0) or lev_long_pct > ext_long_th:
                flag = "extreme_long"
            elif (pctile is not None and pctile <= 10.0) or lev_long_pct < ext_short_th:
                flag = "extreme_short"

            signal = "neutral"
            if lev_long_pct > 60.0 or (pctile is not None and pctile >= 75.0):
                signal = "bullish"
            elif lev_long_pct < 40.0 or (pctile is not None and pctile <= 25.0):
                signal = "bearish"

            cot_entry = {
                "asset_mgr_net": asset_mgr_net,
                "leveraged_net": leveraged_net,
                "leveraged_net_4wk_avg": int(lev_net_4wk_avg),
                "leveraged_long_pct": round(lev_long_pct, 1),
                "percentile_rank": pctile,
                "signal": signal,
                "flag": flag,
                "trend": trend,
                "trend_strength": int(trend_strength),
                "market_code": m_code,
                "symbol": symbol,
            }
            if symbol in ("USDJPY", "USDCAD", "USDCHF"):
                cot_entry["pair_signal"] = (
                    "bearish" if signal == "bullish" else ("bullish" if signal == "bearish" else "neutral")
                )
            else:
                cot_entry["pair_signal"] = signal

            result[m_code] = cot_entry
            if symbol:
                sym_entry = dict(cot_entry)
                # Invert for USD-base pairs since foreign currency CME futures (JPY 097741, CAD 090741, CHF 092741)
                # quote Foreign/USD. Long foreign currency = USD pair falls (Bearish pair).
                if symbol in ("USDJPY", "USDCAD", "USDCHF"):
                    sym_entry["signal"] = cot_entry["pair_signal"]
                    if flag == "extreme_long":
                        sym_entry["flag"] = "extreme_short"
                    elif flag == "extreme_short":
                        sym_entry["flag"] = "extreme_long"
                result[symbol] = sym_entry

        return result

    async def compute_surprise_summary(self, session: AsyncSession) -> dict:
        """Mengagregasi sentimen kalender ekonomi (surprise score) secara deterministik dengan time decay & tier weighting."""
        two_weeks_ago = clock.now() - timedelta(days=14)
        now_dt = clock.now()

        q = select(EconomicCalendar).where(
            EconomicCalendar.event_time >= two_weeks_ago,
            EconomicCalendar.event_time <= now_dt,
            EconomicCalendar.surprise_score.is_not(None),
        )
        events = (await session.execute(q)).scalars().all()

        if not events:
            return {}

        currency_scores = {}
        for e in events:
            cur = e.currency
            if cur not in currency_scores:
                currency_scores[cur] = 0.0

            # Exponential time decay (half-life ~ 4 days, fresh events dominate)
            ev_time = clock.ensure_utc(e.event_time) if e.event_time else None
            days_old = max(0.0, (now_dt - ev_time).total_seconds() / 86400.0) if ev_time else 0.0
            decay = max(0.20, 2.71828 ** (-days_old / 4.0))

            # Tiered impact weighting (High Tier-1 is 4.0x, Medium 1.5x, Low 0.5x)
            impact_weight = 1.5
            if e.impact == "high":
                impact_weight = 4.0
            elif e.impact == "low":
                impact_weight = 0.5

            currency_scores[cur] += float(e.surprise_score or 0.0) * impact_weight * decay

        result = {}
        for cur, score in currency_scores.items():
            if score > 2.0:
                trend = "positive"
                label = "data_beating_expectations"
            elif score < -2.0:
                trend = "negative"
                label = "data_missing_expectations"
            else:
                trend = "neutral"
                label = "data_mixed"

            result[cur] = {"score": round(score, 2), "trend": trend, "label": label}

        return result

    async def run_all_and_save(
        self, session: AsyncSession, symbols: Optional[list[str]] = None, timeframes: Optional[list[str]] = None
    ):
        """Menjalankan seluruh rutin pre-komputasi dan menyimpannya di DB (SystemConfig)."""
        logger.info("Running Macro pre-computations...")

        # Periksa apakah data COT berubah sejak pra-komputasi terakhir
        should_recompute_cot = await self._should_recompute_cot(session)

        if should_recompute_cot:
            try:
                cot = await self.compute_cot_signals(session)
                if self.settings and self.settings.get("ssvp", {}).get("validate_precomputed_signals", True):
                    if cot:
                        cot = await self._validate_cot_signals_against_price(session, cot)
                        logger.info("COT signals validated against price action")
                logger.info("COT signals recomputed (data changed)")
            except Exception as e:
                logger.error(f"Macro pre-computation (COT) failed: {e}")
                cot = {}
        else:
            # Gunakan ulang sinyal COT dari komputasi sebelumnya
            existing_cfg = (
                (
                    await session.execute(
                        select(SystemConfig).where(
                            SystemConfig.key.in_(["llm_preprocessed_latest", "gemini_preprocessed_latest"])
                        )
                    )
                )
                .scalars()
                .first()
            )
            existing_data = {}
            if existing_cfg and existing_cfg.value:
                try:
                    existing_data = json.loads(existing_cfg.value)
                except Exception:
                    pass
            cot = existing_data.get("cot_signals", {})
            logger.info("COT signals reused (no COT data change since last precompute)")

        # Update summary ekonomi hanya jika ada event baru yang terskor
        should_recompute_surprise = await self._should_recompute_surprise(session)
        if should_recompute_surprise:
            try:
                surprises = await self.compute_surprise_summary(session)
                now_str = datetime.now(timezone.utc).isoformat()
                await self._mark_surprise_recomputed(session, now_str)
                logger.info("Surprise summary recomputed")
            except Exception as e:
                logger.error(f"Macro pre-computation (Surprise) failed: {e}")
                surprises = {}
        else:
            existing_cfg = (
                (
                    await session.execute(
                        select(SystemConfig).where(
                            SystemConfig.key.in_(["llm_preprocessed_latest", "gemini_preprocessed_latest"])
                        )
                    )
                )
                .scalars()
                .first()
            )
            existing_data = {}
            if existing_cfg and existing_cfg.value:
                try:
                    existing_data = json.loads(existing_cfg.value)
                except Exception:
                    pass
            surprises = existing_data.get("surprise_summary", {})
            logger.info("Surprise summary reused (no new surprise scores)")

        # === SANITY CHECK COT SIGNALS ===
        if cot:
            for market_code, signal_data in cot.items():
                if not isinstance(signal_data, dict):
                    continue
                signal = signal_data.get("signal", "")
                if signal not in ("bullish", "bearish", "neutral", "extreme_long", "extreme_short"):
                    logger.warning(
                        f"Macro COT signal for {market_code} has unexpected value: {signal}. Setting to neutral."
                    )
                    cot[market_code]["signal"] = "neutral"
                    cot[market_code]["_quality"] = "corrected"

        cot_narrative = await self._synthesize_cot_narrative(cot) if cot else ""
        combined = {
            "cot_signals": cot,
            "surprise_summary": surprises,
            "cot_narrative": cot_narrative,
            "computed_at": clock.now().isoformat(),
        }

        if clock.is_simulated():
            return
        payload_str = json.dumps(combined)
        for key in ("llm_preprocessed_latest", "gemini_preprocessed_latest"):
            cfg = (await session.execute(select(SystemConfig).where(SystemConfig.key == key))).scalar_one_or_none()
            if cfg:
                cfg.value = payload_str
            else:
                session.add(SystemConfig(key=key, value=payload_str))
        await session.commit()
        logger.info("Macro pre-computations saved.")

    async def _should_recompute_cot(self, session: AsyncSession) -> bool:
        """Cek apakah data COT ter-update sejak pre-komputasi terakhir."""
        now_date = clock.now().date()
        latest_cot_date = (
            await session.execute(select(func.max(COTReport.report_date)).where(COTReport.report_date <= now_date))
        ).scalar_one_or_none()

        if not latest_cot_date:
            return True

        latest_date_str = str(latest_cot_date.date())
        should_recompute = False

        for last_precompute_key in ("cot_last_report_date", "gemini_cot_last_report_date"):
            last_cfg = (
                await session.execute(select(SystemConfig).where(SystemConfig.key == last_precompute_key))
            ).scalar_one_or_none()

            if not last_cfg or not last_cfg.value or last_cfg.value != latest_date_str:
                should_recompute = True
                if not last_cfg:
                    session.add(SystemConfig(key=last_precompute_key, value=latest_date_str))
                else:
                    last_cfg.value = latest_date_str

        if should_recompute and not clock.is_simulated():
            await session.commit()
            return True

        return False

    async def _should_recompute_surprise(self, session: AsyncSession) -> bool:
        """Cek apakah terdapat data surprise ekonomi baru sejak pre-komputasi terakhir (tanpa commit prematur)."""
        primary_key = "surprise_last_recompute"
        last_cfg = (
            await session.execute(select(SystemConfig).where(SystemConfig.key == primary_key))
        ).scalar_one_or_none()

        if not last_cfg or not last_cfg.value:
            return True

        last_time = datetime.fromisoformat(last_cfg.value)
        if last_time.tzinfo is None:
            last_time = last_time.replace(tzinfo=timezone.utc)

        now_dt = clock.now()
        new_surprises = (
            await session.execute(
                select(func.count(EconomicCalendar.id))
                .where(EconomicCalendar.fetched_at > last_time)
                .where(EconomicCalendar.event_time <= now_dt)
                .where(EconomicCalendar.surprise_score.is_not(None))
            )
        ).scalar_one_or_none() or 0

        return new_surprises > 0

    async def _mark_surprise_recomputed(self, session: AsyncSession, now_str: str) -> None:
        """Memperbarui penanda waktu setelah komputasi surprise sukses."""
        if clock.is_simulated():
            return
        for k in ("surprise_last_recompute", "gemini_surprise_last_recompute"):
            cfg = (await session.execute(select(SystemConfig).where(SystemConfig.key == k))).scalar_one_or_none()
            if cfg:
                cfg.value = now_str
            else:
                session.add(SystemConfig(key=k, value=now_str))
        await session.commit()


# Backward compatibility alias
GeminiPreprocessor = MacroPreprocessor
