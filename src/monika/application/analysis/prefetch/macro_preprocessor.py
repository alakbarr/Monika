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
from typing import Any, Optional

import monika.core.primitives.clock as clock

from monika.application.analysis.prompt.prompt_compiler import PromptCompiler
from monika.domain.market.instrument_identity import COT_CODE_TO_SYMBOL_MAP
from monika.domain.ports.analysis_repository import get_analysis_data_port
from monika.domain.ports.macro_data_port import get_macro_data_port
from monika.domain.ports.runtime_ports import get_client_for_task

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


from monika.application.analysis.prefetch.macro_precompute_cache import (
    _COT_DATE_CONFIG_KEYS,
    _PRECOMPUTED_CONFIG_KEYS,
    _SURPRISE_DECAY_TTL_SECONDS,
    _as_utc,
    _extract_latest_cot_date_str,
    _is_cot_cache_stale,
    _is_not_future_timestamp as _is_not_future_timestamp,
    _is_surprise_cache_stale,
    _is_timestamp_older_than as _is_timestamp_older_than,
    _parse_preprocessed_json,
    _read_preprocessed_raw,
    _resolve_cot_fingerprint,
    _resolve_surprise_fingerprint,
    get_fresh_precomputed_macro as get_fresh_precomputed_macro,
)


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

    async def _validate_cot_signals_against_price(self, session: Any, cot_signals: dict) -> dict:
        """
        Cross-validate COT interpretation against actual price momentum.

        If COT positioning contradicts 5-day price momentum beyond asset-specific volatility thresholds,
        mark the signal as LOW CONFIDENCE and record divergence details without blocking downstream pipelines.
        """
        data_port = get_analysis_data_port(session)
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
            if not pair_direction:
                pair_direction = cot_signals[keys[0]].get("signal", "neutral")
            if not pair_direction:
                pair_direction = "neutral"

            # Get 5-day price direction (anchored to avoid look-ahead)
            bars = await data_port.get_ohlcv_bars(symbol, "D1", limit=5, as_of=now_dt) if data_port is not None else []

            if len(bars) < 3:
                for k in keys:
                    validated[k] = {**validated[k], "_confidence": "unverified"}
                continue

            last_close = float(bars[-1]["close"])
            first_close = float(bars[0]["close"])
            price_change_pct = (last_close - first_close) / first_close
            move_threshold = float(asset_thresholds.get(symbol, default_threshold))

            if abs(price_change_pct) < move_threshold:
                for k in keys:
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
                    validated[k] = {
                        **validated[k],
                        "_confidence": "low",
                        "_conflict": True,
                        "_conflict_detail": conflict_detail,
                        "_price_change_5d": round(price_change_pct, 4),
                    }
            else:
                for k in keys:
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
                force_anchor_for_capable=False,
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

    async def compute_cot_signals(self, session: Any) -> dict:
        """Menghitung posisi net COT secara deterministik."""
        from collections import defaultdict

        macro_port = get_macro_data_port(session)
        if macro_port is None:
            return {}
        now_dt = clock.now()
        reports = await macro_port.get_all_cot_reports_until(now_dt)

        if not reports:
            return {}

        history_by_market = defaultdict(list)
        for r in reports:
            # Ambil hingga 52 minggu (1 tahun) data mingguan untuk rolling percentile standar institusional
            m_code = r["market_code"]
            if len(history_by_market[m_code]) < 52:
                history_by_market[m_code].append(r)

        result = {}
        for m_code, reps in history_by_market.items():
            reps.sort(key=lambda x: x["report_date"])  # Chronological
            latest = reps[-1]

            asset_mgr_net = latest["asset_mgr_long"] - latest["asset_mgr_short"]
            leveraged_net = latest["leveraged_long"] - latest["leveraged_short"]

            total_lev = latest["leveraged_long"] + latest["leveraged_short"]
            lev_long_pct = (latest["leveraged_long"] / total_lev * 100) if total_lev > 0 else 50.0

            # 4wk avg (spesifik 4 minggu terakhir)
            recent_4wk = reps[-4:]
            lev_nets_4wk = [r["leveraged_long"] - r["leveraged_short"] for r in recent_4wk]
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
                            float(r.get("leveraged_long") or 0)
                            / (float(r.get("leveraged_long") or 0) + float(r.get("leveraged_short") or 0) or 1.0)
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

            rep_dt = latest.get("report_date")
            rep_iso = str(rep_dt.date() if isinstance(rep_dt, datetime) else rep_dt) if rep_dt else None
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
                "report_date": rep_iso,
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

    async def compute_surprise_summary(self, session: Any) -> dict:
        """Mengagregasi sentimen kalender ekonomi (surprise score) secara deterministik dengan time decay & tier weighting."""
        macro_port = get_macro_data_port(session)
        if macro_port is None:
            return {}
        two_weeks_ago = clock.now() - timedelta(days=14)
        now_dt = clock.now()

        events = [
            e
            for e in await macro_port.get_economic_calendar(start_time=two_weeks_ago, end_time=now_dt)
            if e.get("surprise_score") is not None
        ]

        if not events:
            return {}

        currency_scores = {}
        for e in events:
            cur = e["currency"]
            if cur not in currency_scores:
                currency_scores[cur] = 0.0

            # Exponential time decay (half-life ~ 4 days, fresh events dominate)
            raw_ev_time = e.get("event_time")
            ev_time = clock.ensure_utc(raw_ev_time) if raw_ev_time else None
            days_old = max(0.0, (now_dt - ev_time).total_seconds() / 86400.0) if ev_time else 0.0
            decay = max(0.20, 2.71828 ** (-days_old / 4.0))

            # Tiered impact weighting (High Tier-1 is 4.0x, Medium 1.5x, Low 0.5x)
            impact_weight = 1.5
            if e.get("impact") == "high":
                impact_weight = 4.0
            elif e.get("impact") == "low":
                impact_weight = 0.5

            currency_scores[cur] += float(e.get("surprise_score") or 0.0) * impact_weight * decay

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
        self, session: Any, symbols: Optional[list[str]] = None, timeframes: Optional[list[str]] = None
    ):
        """Menjalankan seluruh rutin pre-komputasi dan menyimpannya di DB (SystemConfig)."""
        logger.info("Running Macro pre-computations...")
        now_dt = clock.now()
        data_port = get_analysis_data_port(session)

        # Periksa apakah data COT berubah sejak pra-komputasi terakhir
        should_recompute_cot = await self._should_recompute_cot(session)
        cot_compute_ok = False

        if should_recompute_cot:
            try:
                cot = await self.compute_cot_signals(session)
                if self.settings and self.settings.get("ssvp", {}).get("validate_precomputed_signals", True):
                    if cot:
                        cot = await self._validate_cot_signals_against_price(session, cot)
                        logger.info("COT signals validated against price action")
                cot_compute_ok = True
                logger.info("COT signals recomputed (data changed)")
            except Exception as e:
                logger.error(f"Macro pre-computation (COT) failed: {e}")
                cot = {}
        else:
            existing_val = await _read_preprocessed_raw(data_port=data_port)
            existing_data: dict[str, Any] = {}
            if existing_val:
                try:
                    existing_data = _parse_preprocessed_json(existing_val) or {}
                except Exception as exc:
                    logger.debug("MacroPreprocessor COT merge parse skipped: %s", exc)
            cot = existing_data.get("cot_signals", {})
            logger.info("COT signals reused (no COT data change since last precompute)")

        # Update summary ekonomi hanya jika ada event baru yang terskor atau decay TTL terlewati
        should_recompute_surprise = await self._should_recompute_surprise(session)
        if should_recompute_surprise:
            try:
                surprises = await self.compute_surprise_summary(session)
                await self._mark_surprise_recomputed(session, now_dt.isoformat())
                logger.info("Surprise summary recomputed")
            except Exception as e:
                logger.error(f"Macro pre-computation (Surprise) failed: {e}")
                surprises = {}
        else:
            existing_val = await _read_preprocessed_raw(data_port=data_port)
            existing_data = {}
            if existing_val:
                try:
                    existing_data = _parse_preprocessed_json(existing_val) or {}
                except Exception as exc:
                    logger.debug("MacroPreprocessor surprise summary merge parse skipped: %s", exc)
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
        macro_port = get_macro_data_port(session)
        cot_fp = await _resolve_cot_fingerprint(macro_port, now_dt)
        surp_fp = await _resolve_surprise_fingerprint(macro_port, now_dt)

        combined: dict[str, Any] = {
            "cot_signals": cot,
            "surprise_summary": surprises,
            "cot_narrative": cot_narrative,
            "computed_at": now_dt.isoformat(),
        }
        if cot_fp is not None:
            combined["cot_fingerprint"] = cot_fp
        if surp_fp is not None:
            combined["surprise_fingerprint"] = surp_fp

        if clock.is_simulated():
            return
        payload_str = json.dumps(combined)
        if data_port is not None:
            for key in _PRECOMPUTED_CONFIG_KEYS:
                await data_port.set_system_config(key, payload_str)
            if should_recompute_cot and cot_compute_ok:
                latest_date_str = _extract_latest_cot_date_str(cot)
                if not latest_date_str and macro_port is not None:
                    latest_cot_dt = await macro_port.get_max_cot_report_date(now_dt)
                    if latest_cot_dt:
                        latest_date_str = str(latest_cot_dt.date() if hasattr(latest_cot_dt, "date") else latest_cot_dt)
                if latest_date_str:
                    for last_precompute_key in _COT_DATE_CONFIG_KEYS:
                        await data_port.set_system_config(last_precompute_key, latest_date_str)
        logger.info("Macro pre-computations saved.")

    async def _should_recompute_cot(self, session: Any) -> bool:
        """Cek apakah data COT ter-update sejak pre-komputasi terakhir (tanpa commit prematur)."""
        macro_port = get_macro_data_port(session)
        data_port = get_analysis_data_port(session)
        now_dt = clock.now()
        latest_cot_date = await macro_port.get_max_cot_report_date(now_dt) if macro_port is not None else None

        if not latest_cot_date:
            return True

        latest_date_str = str(latest_cot_date.date() if hasattr(latest_cot_date, "date") else latest_cot_date)
        should_recompute = False

        for last_precompute_key in _COT_DATE_CONFIG_KEYS:
            last_val = await data_port.get_system_config(last_precompute_key) if data_port is not None else None
            if not last_val or last_val != latest_date_str:
                should_recompute = True
                break

        live_fp = await _resolve_cot_fingerprint(macro_port, now_dt)
        if not should_recompute and live_fp is not None:
            raw_existing = await _read_preprocessed_raw(data_port=data_port)
            try:
                existing_data = _parse_preprocessed_json(raw_existing) or {}
                should_recompute = _is_cot_cache_stale(existing_data, live_fp)
            except Exception:
                should_recompute = True

        return bool(should_recompute and not clock.is_simulated())

    async def _should_recompute_surprise(self, session: Any) -> bool:
        """Cek apakah terdapat data surprise ekonomi baru atau decay TTL terlewati."""
        data_port = get_analysis_data_port(session)
        macro_port = get_macro_data_port(session)
        last_val = await data_port.get_system_config("surprise_last_recompute") if data_port is not None else None

        if not last_val:
            return True

        last_time = _as_utc(datetime.fromisoformat(last_val))
        now_dt = clock.now()
        if (now_dt - last_time).total_seconds() >= _SURPRISE_DECAY_TTL_SECONDS:
            return True

        new_surprises = (
            await macro_port.count_new_surprise_events_since(last_time, now_dt) if macro_port is not None else 0
        )
        if new_surprises > 0:
            return True

        live_fp = await _resolve_surprise_fingerprint(macro_port, now_dt)
        if live_fp is not None:
            raw_existing = await _read_preprocessed_raw(data_port=data_port)
            try:
                existing_data = _parse_preprocessed_json(raw_existing) or {}
                return _is_surprise_cache_stale(existing_data, live_fp, now_dt)
            except Exception:
                return True

        return False

    async def _mark_surprise_recomputed(self, session: Any, now_str: str) -> None:
        """Memperbarui penanda waktu setelah komputasi surprise sukses."""
        if clock.is_simulated():
            return
        data_port = get_analysis_data_port(session)
        if data_port is not None:
            for k in ("surprise_last_recompute", "gemini_surprise_last_recompute"):
                await data_port.set_system_config(k, now_str)


# Backward compatibility alias
GeminiPreprocessor = MacroPreprocessor
