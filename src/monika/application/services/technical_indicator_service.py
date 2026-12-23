# ==============================================================================
# File: application/services/technical_indicator_service.py
# Monika Technical Indicator Application Service
# ==============================================================================

"""
Technical Indicator Application Service.

Orchestrates technical indicator computation by composing pure domain calculators
in `monika.domain.indicators.technical` with an injected `TechnicalIndicatorStorePort`
(F6-CRIT-23: composition + savepoint isolation, zero SQLAlchemy/infrastructure imports).
"""

from __future__ import annotations

import asyncio
import copy
import logging
import threading
from datetime import datetime, timezone
from typing import Any, Optional, Protocol, runtime_checkable

import pandas as pd

from monika.application.services.workspace_chart import (
    evaluate_workspace_indicators,
    normalize_chart_workspace_config,
)
from monika.core.primitives import clock
from monika.core.serialization import fast_json
from monika.domain.indicators.technical import (
    TechnicalIndicatorCalculator as DomainTechnicalIndicatorCalculator,
)
from monika.domain.market.instrument_identity import is_equity_cfd_symbol
from monika.domain.market.market_data_bus import MarketDataBus
from monika.domain.ports.indicator_store_port import TechnicalIndicatorStorePort

logger = logging.getLogger("TradingAgent.Services.TechnicalIndicator")
_WARNED_INSUFFICIENT_BARS: set[str] = set()


@runtime_checkable
class _SupportsCommitTx(Protocol):
    """Optional extension protocol for indicator stores exposing explicit transaction commit."""

    async def commit_tx(self, tx: Optional[object] = None) -> None: ...


class TechnicalIndicatorService:
    """
    Application Service computing and persisting technical indicators via composition
    over DomainTechnicalIndicatorCalculator and TechnicalIndicatorStorePort.
    """

    _HOT_CACHE: dict[tuple[str, str, str], list[dict[str, Any]]] = {}
    _HOT_CACHE_LOCK = threading.Lock()

    @classmethod
    def get_cached_indicator(cls, symbol: str, timeframe: str, indicator_name: str) -> Optional[dict[str, Any]]:
        with cls._HOT_CACHE_LOCK:
            history = cls._HOT_CACHE.get((symbol, timeframe, indicator_name))
            if history:
                return history[-1]
        return None

    @classmethod
    def get_cached_history(
        cls, symbol: str, timeframe: str, indicator_name: str, limit: int = 15
    ) -> list[dict[str, Any]]:
        with cls._HOT_CACHE_LOCK:
            history = cls._HOT_CACHE.get((symbol, timeframe, indicator_name))
            if history:
                return history[-limit:]
        return []

    @classmethod
    def update_hot_cache(
        cls,
        symbol: str,
        timeframe: str,
        clean_indicators: dict[datetime, list[dict[str, Any]]],
    ) -> None:
        with cls._HOT_CACHE_LOCK:
            for ts, entries in clean_indicators.items():
                for entry in entries:
                    name = entry.get("name")
                    if not name:
                        continue
                    val = entry.get("value")
                    if val is None and "value_json" in entry:
                        try:
                            val = fast_json.loads(entry["value_json"])
                        except Exception:
                            val = entry["value_json"]
                    key = (symbol, timeframe, str(name))
                    if key not in cls._HOT_CACHE:
                        if len(cls._HOT_CACHE) > 500:
                            for old_k in list(cls._HOT_CACHE.keys())[:200]:
                                cls._HOT_CACHE.pop(old_k, None)
                        cls._HOT_CACHE[key] = []
                    item = {"timestamp": ts, "value": val}
                    history = cls._HOT_CACHE[key]
                    if history and history[-1]["timestamp"] == ts:
                        history[-1] = item
                    elif not history or history[-1]["timestamp"] < ts:
                        history.append(item)
                    if len(history) > 50:
                        cls._HOT_CACHE[key] = history[-50:]

    @classmethod
    def trim_hot_cache(cls, max_items: int = 30) -> int:
        trimmed = 0
        with cls._HOT_CACHE_LOCK:
            for key, history in list(cls._HOT_CACHE.items()):
                if len(history) > max_items:
                    trimmed += len(history) - max_items
                    cls._HOT_CACHE[key] = history[-max_items:]
        return trimmed

    def __init__(
        self,
        session: Optional[object] = None,
        settings: Optional[dict[str, Any]] = None,
        *,
        store: Optional[TechnicalIndicatorStorePort] = None,
        mt5_client: Optional[object] = None,
    ) -> None:
        self.session: Optional[object] = session
        self.settings: dict[str, Any] = settings or {}
        self._calculator = DomainTechnicalIndicatorCalculator(settings=self.settings)
        self._store: Optional[TechnicalIndicatorStorePort] = store
        self.mt5_client: Optional[object] = mt5_client
        cfg = self.settings.get("trading", {}).get("indicators", {}) or self.settings.get("indicators", {})
        self.ma_periods: list[int] = list(cfg.get("ma_periods", [20, 50, 200]))
        self.rsi_period: int = int(cfg.get("rsi_period", 14))
        self.stoch_k: int = int(cfg.get("stochastic_k", 14))
        self.stoch_d: int = int(cfg.get("stochastic_d", 3))
        self.macd_fast: int = int(cfg.get("macd_fast", 12))
        self.macd_slow: int = int(cfg.get("macd_slow", 26))
        self.macd_signal: int = int(cfg.get("macd_signal", 9))
        self.bb_period: int = int(cfg.get("bollinger_period", 20))
        self.bb_std: float = float(cfg.get("bollinger_std", 2.0))
        self.atr_period: int = int(cfg.get("atr_period", 14))
        self.adx_period: int = int(cfg.get("adx_period", 14))
        self._last_computed_epochs: dict[str, int] = {}
        self._workspace_df_cache: dict[tuple[str, str], pd.DataFrame] = {}

    def _get_store(self) -> TechnicalIndicatorStorePort:
        if self._store is None:
            from monika.core.container import resolve_port

            self._store = resolve_port("technical_indicator_store", TechnicalIndicatorStorePort)
        return self._store

    def _sync_calculator_params(self) -> DomainTechnicalIndicatorCalculator:
        calc = self._calculator
        calc.ma_periods = list(self.ma_periods)
        calc.rsi_period = self.rsi_period
        calc.stoch_k = self.stoch_k
        calc.stoch_d = self.stoch_d
        calc.macd_fast = self.macd_fast
        calc.macd_slow = self.macd_slow
        calc.macd_signal = self.macd_signal
        calc.bb_period = self.bb_period
        calc.bb_std = self.bb_std
        calc.atr_period = self.atr_period
        calc.adx_period = self.adx_period
        return calc

    def _compute_all(self, df: pd.DataFrame, *, include_json: bool = True) -> dict[datetime, list[dict[str, Any]]]:
        return self._sync_calculator_params()._compute_all(df, include_json=include_json)

    async def compute_and_save(self, symbol: str, timeframe: str) -> int:
        if self.session is None:
            logger.warning(
                f"No DB session provided to TechnicalIndicatorService, cannot compute and save for {symbol}/{timeframe}"
            )
            return 0
        df = await self._load_ohlcv(symbol, timeframe)
        if df is None:
            logger.warning(f"No OHLCV data for {symbol}/{timeframe}")
            return 0

        min_bars = max(self.ma_periods) if self.ma_periods else 30
        if len(df) < min_bars:
            warn_key = f"{symbol}/{timeframe}"
            if warn_key not in _WARNED_INSUFFICIENT_BARS:
                _WARNED_INSUFFICIENT_BARS.add(warn_key)
                logger.warning(f"Insufficient OHLCV bars for {symbol}/{timeframe}: have {len(df)}, need {min_bars}.")
            else:
                logger.debug(f"Insufficient OHLCV bars for {symbol}/{timeframe}: have {len(df)}, need {min_bars}.")
            if len(df) < 20:
                return 0
            computable_periods = [p for p in self.ma_periods if p <= len(df)]
            if not computable_periods:
                return 0
            local_calc = copy.copy(self._sync_calculator_params())
            local_calc.ma_periods = computable_periods
            indicators = await asyncio.to_thread(local_calc._compute_all, df, include_json=False)
            saved = await self._save(symbol, timeframe, indicators)
        else:
            indicators = await asyncio.to_thread(self._compute_all, df, include_json=False)
            saved = await self._save(symbol, timeframe, indicators)

        if not is_equity_cfd_symbol(symbol):
            try:
                from monika.application.services.order_flow_service import OrderFlowService

                of_snapshot = await OrderFlowService.analyze_order_flow(
                    session=self.session,
                    symbol=symbol,
                    df=df,
                    timeframe=timeframe,
                    mt5_client=self.mt5_client,
                )
                of_payload = of_snapshot.to_dict()
                of_payload["order_flow_mode"] = str(of_payload.get("mode") or "unavailable")
                of_payload["orderbook_imbalance"] = of_payload.get("order_book_imbalance")
                of_payload["cvd"] = of_payload.get("cvd_session_delta")
                try:
                    import math
                    from monika.domain.indicators.microstructure import get_microstructure_metrics

                    micro = get_microstructure_metrics(symbol=symbol, ohlcv_df=df)
                    for mk in ("kyle_lambda", "amihud_illiquidity", "roll_spread"):
                        mv = micro.get(mk)
                        if isinstance(mv, (int, float)) and not isinstance(mv, bool) and math.isfinite(float(mv)):
                            of_payload[mk] = float(mv)
                        elif mk in micro:
                            of_payload[mk] = None
                except Exception as micro_err:
                    logger.debug("Microstructure metrics skipped for %s/%s: %s", symbol, timeframe, micro_err)
                bar_ts = pd.Timestamp(str(df.index[-1])).to_pydatetime()
                assert isinstance(bar_ts, datetime)
                bar_ts = (
                    bar_ts.replace(tzinfo=timezone.utc) if bar_ts.tzinfo is None else bar_ts.astimezone(timezone.utc)
                )
                await self._get_store().save_order_flow_snapshot(
                    symbol=symbol,
                    timeframe=timeframe,
                    payload_json=fast_json.dumps(of_payload),
                    timestamp=bar_ts,
                    tx=self.session,
                )
            except Exception as of_err:
                logger.debug(f"OrderFlow snapshot save failed for {symbol}: {of_err}")

        logger.debug(f"Saved {saved} indicator rows for {symbol}/{timeframe}")
        return saved

    async def compute_all_symbols(
        self, symbols: list[str], timeframes: list[str], force: bool = False
    ) -> dict[str, int]:
        """Compute indicators across all symbol/timeframe pairs with per-pair savepoint isolation (F6-CRIT-23)."""
        store = self._get_store()
        results: dict[str, int] = {}
        bus = MarketDataBus.get_instance()

        latest_price_map: dict[tuple[str, str], datetime] = {}
        latest_ind_map: dict[tuple[str, str], datetime] = {}
        if not force and self.session is not None:
            try:
                latest_price_map, latest_ind_map = await store.fetch_latest_timestamps(
                    symbols, timeframes, tx=self.session
                )
            except Exception as batch_err:
                logger.debug(f"Batch timestamp check failed, will fall back to individual checks: {batch_err}")

        for symbol in symbols:
            for tf in timeframes:
                key = f"{symbol}/{tf}"
                try:
                    bus_ts = bus.get_latest_timestamp(symbol, tf)
                    if not force and bus_ts is not None and key in self._last_computed_epochs:
                        if bus_ts == self._last_computed_epochs[key]:
                            results[key] = 0
                            continue

                    if not force and self.session is not None:
                        latest_price_ts = latest_price_map.get((symbol, tf))
                        latest_ind_ts = latest_ind_map.get((symbol, tf))
                        if isinstance(latest_price_ts, datetime) and isinstance(latest_ind_ts, datetime):
                            p_ts = latest_price_ts
                            i_ts = latest_ind_ts
                            if tf.upper() == "D1":
                                p_ts = (
                                    p_ts.astimezone(timezone.utc).replace(hour=0, minute=0, second=0, microsecond=0)
                                    if p_ts.tzinfo
                                    else p_ts.replace(hour=0, minute=0, second=0, microsecond=0)
                                )
                                i_ts = (
                                    i_ts.astimezone(timezone.utc).replace(hour=0, minute=0, second=0, microsecond=0)
                                    if i_ts.tzinfo
                                    else i_ts.replace(hour=0, minute=0, second=0, microsecond=0)
                                )
                            if p_ts == i_ts:
                                self._last_computed_epochs[key] = bus_ts or int(latest_price_ts.timestamp())
                                results[key] = 0
                                continue

                    async with store.isolated_savepoint(self.session):
                        n = await self.compute_and_save(symbol, tf)
                    if isinstance(store, _SupportsCommitTx):
                        await store.commit_tx(self.session)
                    if bus_ts is not None:
                        self._last_computed_epochs[key] = bus_ts
                    results[key] = n
                except Exception as e:
                    logger.error(f"Indicator computation failed for {key}: {e}")
                    try:
                        await store.rollback_and_expunge(self.session)
                    except Exception as rb_exc:
                        logger.debug("TechnicalIndicator rollback/expunge failed for %s: %s", key, rb_exc)
                    results[key] = 0

        try:
            await store.expunge_tx(self.session)
        except Exception as exc:
            logger.debug("TechnicalIndicator session expunge skipped: %s", exc)

        total_rows = sum(results.values())
        logger.info(f"Technical indicators complete: {len(results)} pairs ({total_rows} indicator rows computed)")
        return results

    async def compute_chart_workspace_payload(
        self,
        symbol: str,
        timeframe: str,
        count: int = 250,
        workspace_config: Optional[dict[str, Any]] = None,
        ohlcv_rows: Optional[list[dict[str, Any]]] = None,
    ) -> dict[str, Any]:
        cfg = normalize_chart_workspace_config(workspace_config)
        if ohlcv_rows:
            df = pd.DataFrame(ohlcv_rows)
            time_col = next((c for c in ("timestamp", "time") if c in df.columns), None)
            if time_col is not None:
                df["timestamp"] = pd.to_datetime(df[time_col], utc=True)
                df.set_index("timestamp", inplace=True)
                if not df.index.is_monotonic_increasing:
                    df.sort_index(inplace=True)
                df = df.loc[~df.index.duplicated(keep="last")]
        else:
            df = await self._load_ohlcv(symbol, timeframe)
            if (df is None or len(df) == 0) and self.session is not None:
                try:
                    from monika.application.services.market_data_service import MarketDataService

                    md_svc: Any = getattr(self, "market_data_service", None) or MarketDataService
                    if hasattr(md_svc, "ensure_bars"):
                        await md_svc.ensure_bars(
                            symbol=symbol,
                            timeframe=timeframe,
                            count=max(count + 200, 300),
                            session=self.session,
                        )
                        df = await self._load_ohlcv(symbol, timeframe)
                except Exception as e:
                    logger.debug(f"Failed to ensure bars for {symbol}/{timeframe}: {e}")

        if df is None or len(df) == 0:
            return evaluate_workspace_indicators(pd.DataFrame(), cfg, max_bars=count)
        return await asyncio.to_thread(evaluate_workspace_indicators, df, cfg, count)

    def get_cached_workspace_df(self, symbol: str, timeframe: str) -> Optional[pd.DataFrame]:
        """Return DataFrame cached during the last workspace summary pass to prevent redundant loads."""
        return self._workspace_df_cache.get((symbol.strip().upper(), timeframe.strip().upper()))

    async def compute_multi_tf_workspace_summary(
        self,
        symbol: str,
        workspace_config: Optional[dict[str, Any]] = None,
        timeframes: tuple[str, ...] = ("D1", "H4", "H1", "M15"),
    ) -> dict[str, Any]:
        cfg = normalize_chart_workspace_config(workspace_config)
        primary_tf = str(cfg.get("timeframe", "H4")).upper()
        ordered_tfs = list(dict.fromkeys([primary_tf, *timeframes]))

        tf_summaries: dict[str, Any] = {}
        merged_figures: dict[str, float] = {}
        for tf in ordered_tfs:
            df = await self._load_ohlcv(symbol, tf)
            if df is not None and not df.empty:
                self._workspace_df_cache[(symbol.strip().upper(), tf.strip().upper())] = df
            if df is not None and len(df) >= 5:
                eval_res = await asyncio.to_thread(evaluate_workspace_indicators, df, cfg, 30)
            else:
                eval_res = evaluate_workspace_indicators(pd.DataFrame(), cfg, 30)

            overall_data = eval_res.get("overall", {})
            bias_upper = str(overall_data.get("bias", "neutral")).upper()
            align_pct = overall_data.get("alignment_pct", 0.0)

            tf_summaries[tf] = {
                "bias": bias_upper,
                "bullish_count": overall_data.get("bullish_count", 0),
                "bearish_count": overall_data.get("bearish_count", 0),
                "neutral_count": overall_data.get("neutral_count", 0),
                "alignment_pct": float(align_pct),
                "indicators": eval_res.get("summary", {}),
                "pivot_points": eval_res.get("pivot_points"),
            }
            for k, v in eval_res.get("declared_figures", {}).items():
                merged_figures[f"{tf}_{k}"] = v
                if tf == primary_tf:
                    merged_figures[k] = v

        bullish_tfs = [tf for tf, info in tf_summaries.items() if info["bias"] == "BULLISH"]
        bearish_tfs = [tf for tf, info in tf_summaries.items() if info["bias"] == "BEARISH"]
        if len(bullish_tfs) > len(bearish_tfs):
            overall_bias = "BULLISH"
        elif len(bearish_tfs) > len(bullish_tfs):
            overall_bias = "BEARISH"
        else:
            overall_bias = tf_summaries.get(primary_tf, {}).get("bias", "NEUTRAL")

        prim_info = tf_summaries.get(primary_tf, {})
        prim_total_dir = int(prim_info.get("bullish_count", 0)) + int(prim_info.get("bearish_count", 0))
        prim_align = float(prim_info.get("alignment_pct", 0.0))
        matching_count = len(bullish_tfs if overall_bias == "BULLISH" else bearish_tfs)

        if prim_total_dir >= 3 and prim_align >= 75.0 and matching_count >= 2:
            confluence_adjustment = 2
        elif prim_total_dir >= 1 and prim_align >= 60.0:
            confluence_adjustment = 1
        else:
            confluence_adjustment = 0

        active_preset = cfg.get("active_preset") or cfg.get("preset_id", "smc_institutional")
        report_lines = [
            f"=== TECHNICAL INDICATOR WORKSPACE: {symbol.upper()} ===",
            f"Active Preset: {active_preset} | Primary TF: {primary_tf} | Overall Bias: {overall_bias} (Bullish TFs: {', '.join(bullish_tfs) or 'None'} | Bearish TFs: {', '.join(bearish_tfs) or 'None'})",
            f"Confluence Adjustment: {confluence_adjustment:+d}",
            "",
            f"[Primary TF ({primary_tf}) Active Indicators]",
        ]
        prim_indicators = prim_info.get("indicators", {})
        if prim_indicators:
            for ind_k, ind_v in prim_indicators.items():
                sig = str(ind_v.get("signal", "neutral")).upper()
                report_lines.append(f"- {ind_k}: {ind_v.get('latest')} | {sig} | {ind_v.get('details', '')}")
        else:
            report_lines.append("- No active indicators evaluated")

        report_lines.extend(["", "[Multi-TF Matrix]"])
        for tf in ordered_tfs:
            info = tf_summaries.get(tf, {})
            t_inds = info.get("indicators", {})
            snippets = [
                f"{c}: {t_inds[c].get('latest')} ({t_inds[c].get('signal')})"
                for c in ("RSI_14", "MACD", "Supertrend", "ADX_14")
                if c in t_inds
            ]
            highlight_str = f" | {', '.join(snippets)}" if snippets else ""
            report_lines.append(
                f"- {tf}: {info.get('bias', 'NEUTRAL')} "
                f"(Bull: {info.get('bullish_count', 0)}, Bear: {info.get('bearish_count', 0)}, "
                f"Align: {float(info.get('alignment_pct', 0.0)):.1f}%){highlight_str}"
            )

        return {
            "symbol": symbol.upper(),
            "primary_timeframe": primary_tf,
            "vision_sync_enabled": bool(cfg.get("vision_sync_enabled", True)),
            "active_preset": active_preset,
            "workspace_config": cfg,
            "timeframes": tf_summaries,
            "overall_bias": overall_bias,
            "bullish_tfs": bullish_tfs,
            "bearish_tfs": bearish_tfs,
            "confluence_adjustment": confluence_adjustment,
            "declared_figures": merged_figures,
            "formatted_report": "\n".join(report_lines),
        }

    async def _load_resampled_m30_from_m15(
        self, symbol: str, fetch_limit: int, cutoff: datetime
    ) -> Optional[pd.DataFrame]:
        """Causally aggregate M15 OHLCV bars into 30-minute bars when native M30 data is absent."""
        m15_limit = fetch_limit * 2
        bus = MarketDataBus.get_instance()
        m15_df = bus.get_candles_df(symbol, "M15", count=m15_limit) if not clock.is_simulated() else None
        if m15_df is None or len(m15_df) < 2:
            m15_df = await self._get_store().load_ohlcv_raw(
                symbol, "M15", limit=m15_limit, cutoff=cutoff, tx=self.session
            )
        if m15_df is None or m15_df.empty:
            return None
        work = m15_df.copy()
        work.index = pd.to_datetime(work.index, utc=True)
        if not work.index.is_monotonic_increasing:
            work.sort_index(inplace=True)
        work = work.loc[~work.index.duplicated(keep="last")]
        agg_spec: dict[str, str] = {"open": "first", "high": "max", "low": "min", "close": "last"}
        if "volume" in work.columns:
            agg_spec["volume"] = "sum"
        m30_df = work.resample("30min", origin="epoch").agg(agg_spec).dropna(subset=["close"])
        if m30_df.empty:
            return None
        if "volume" not in m30_df.columns:
            m30_df["volume"] = 0.0
        return m30_df

    async def _load_ohlcv(
        self, symbol: str, timeframe: str, as_of: Optional[datetime] = None
    ) -> Optional[pd.DataFrame]:
        fetch_limit = 1000 if timeframe.upper() in ("D1", "H4") else 500
        cutoff = as_of or clock.now()
        bus = MarketDataBus.get_instance()
        cached_df = bus.get_candles_df(symbol, timeframe, count=fetch_limit) if not clock.is_simulated() else None
        if cached_df is not None and len(cached_df) >= min(fetch_limit, 50):
            df: pd.DataFrame = cached_df.copy()
        else:
            loaded_df = await self._get_store().load_ohlcv_raw(
                symbol, timeframe, limit=fetch_limit, cutoff=cutoff, tx=self.session
            )
            if loaded_df is None and timeframe.upper() == "M30":
                loaded_df = await self._load_resampled_m30_from_m15(symbol, fetch_limit, cutoff)
            if loaded_df is None:
                logger.warning(f"No OHLCV data found for {symbol}/{timeframe}")
                return None
            df = loaded_df

        if not df.index.is_monotonic_increasing:
            df.sort_index(inplace=True)
        df = df.loc[~df.index.duplicated(keep="last")]

        if timeframe.upper() == "D1" and len(df) > 1:
            df.index = pd.to_datetime([pd.Timestamp(t).strftime("%Y-%m-%d") for t in df.index], utc=True)
            df = df.loc[~df.index.duplicated(keep="last")]

        tf_freq_map = {
            "M1": "1min",
            "M5": "5min",
            "M15": "15min",
            "M30": "30min",
            "H1": "1h",
            "H4": "4h",
            "D1": "1D",
        }
        from monika.application.validation.data_validator import is_crypto_symbol

        freq = tf_freq_map.get(timeframe.upper())
        if freq and len(df) > 1 and not is_equity_cfd_symbol(symbol):
            try:
                deduped: pd.DataFrame = df.loc[~df.index.duplicated(keep="last")]
                resampled = (
                    deduped.resample(freq).asfreq() if freq == "1D" else deduped.resample(freq, origin="epoch").asfreq()
                )
                if not resampled["close"].isna().all():
                    if not is_crypto_symbol(symbol):
                        idx_series = pd.Series(pd.DatetimeIndex(resampled.index))
                        dow = idx_series.dt.dayofweek.to_numpy()
                        hr = idx_series.dt.hour.to_numpy()
                        is_weekend = (dow == 5) | ((dow == 6) & (hr < 21)) | ((dow == 4) & (hr >= 22))
                        resampled = resampled[~is_weekend]
                    resampled["close"] = resampled["close"].ffill()
                    resampled["open"] = resampled["open"].fillna(resampled["close"])
                    resampled["high"] = resampled["high"].fillna(resampled["close"])
                    resampled["low"] = resampled["low"].fillna(resampled["close"])
                    resampled["volume"] = resampled["volume"].fillna(0.0)
                    df = resampled if (not resampled.empty and not resampled["close"].isna().all()) else deduped
                else:
                    df = deduped
            except Exception as e:
                logger.debug(f"Resampling error for {symbol}/{timeframe} (fallback to raw): {e}")

        if not df.empty:
            df.index = pd.to_datetime(df.index, utc=True)
        return df

    async def _save(
        self,
        symbol: str,
        timeframe: str,
        indicators: dict[datetime, list[dict[str, Any]]],
    ) -> int:
        clean_indicators: dict[datetime, list[dict[str, Any]]] = {}
        for raw_ts, entries in indicators.items():
            if raw_ts is None or pd.isna(raw_ts):
                continue
            if isinstance(raw_ts, pd.Timestamp):
                ts_pydt = raw_ts.to_pydatetime()
            elif isinstance(raw_ts, datetime):
                ts_pydt = raw_ts
            else:
                parsed_ts = pd.Timestamp(raw_ts)
                if pd.isna(parsed_ts):
                    continue
                ts_pydt = parsed_ts.to_pydatetime()
            assert isinstance(ts_pydt, datetime)
            ts_final = (
                ts_pydt.replace(tzinfo=timezone.utc) if ts_pydt.tzinfo is None else ts_pydt.astimezone(timezone.utc)
            )
            clean_indicators[ts_final] = entries

        self.update_hot_cache(symbol, timeframe, clean_indicators)
        if not clean_indicators or self.session is None:
            return 0
        return await self._get_store().save_indicators(symbol, timeframe, clean_indicators, tx=self.session)

    async def get_latest(self, symbol: str, timeframe: str, indicator_name: str) -> Optional[dict[str, Any]]:
        cached = self.get_cached_indicator(symbol, timeframe, indicator_name)
        if cached is not None:
            return cached
        res = await self._get_store().get_latest_indicator(
            symbol, timeframe, indicator_name, cutoff=clock.now(), tx=self.session
        )
        return dict(res) if res is not None else None

    async def get_snapshot(
        self, symbol: str, timeframe: str, series_depth: int = 15, as_of: Optional[datetime] = None
    ) -> dict[str, Any]:
        cutoff = as_of if as_of is not None else clock.now()
        return dict(
            await self._get_store().get_indicator_snapshot(
                symbol, timeframe, series_depth=series_depth, cutoff=cutoff, tx=self.session
            )
        )


TechnicalIndicatorCalculator = TechnicalIndicatorService
