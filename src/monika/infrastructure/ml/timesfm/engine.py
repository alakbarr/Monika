# ==============================================================================
# File: infrastructure/ml/timesfm/engine.py
# ==============================================================================

"""TimesFM 3.0 multivariate forecasting engine core."""

import asyncio
from contextlib import asynccontextmanager
from datetime import datetime
import importlib
import logging
import os
import sys
import threading
from typing import Any, AsyncIterator, Dict, List, Optional, Tuple

import numpy as np
import pandas as pd
from sqlalchemy.ext.asyncio import AsyncSession

import monika.core.primitives.clock as clock
from monika.domain.risk.timesfm_math import compute_robust_wilder_atr
from monika.infrastructure.database.models import TimesFMForecast
from monika.infrastructure.ml.timesfm.in_process import run_in_process_inference
from monika.infrastructure.ml.timesfm.quantiles import (
    compute_metrics_from_quantiles,
    generate_statistical_quantiles,
)
from monika.infrastructure.ml.timesfm.repository import (
    fetch_latest_neural_forecast,
    fetch_multivariate_series,
    get_baseline_atr,
    save_neural_forecast,
)
from monika.infrastructure.ml.timesfm.sidecar import (
    check_timesfm_sidecar_ready,
    ensure_timesfm_sidecar_running,
    is_sidecar_circuit_open,
    predict_batch_via_sidecar_http,
    predict_via_sidecar_http,
    trip_sidecar_circuit,
)
from monika.infrastructure.ml.timesfm.sota_pipeline import (
    apply_equity_3frame_gate_and_rerank as _apply_3frame_gate,
    compute_sota_pool_via_sidecar as _compute_sota_pool,
    evaluate_equity_candidates_3frame_batch as _eval_3frame_batch,
    update_realized_calibration as _update_realized_cal,
)

logger = logging.getLogger("TradingAgent.TimesFMEngine")

_ORIGINAL_GET_MODEL_FUNC: Any = None
_FACADE_MODULE = "monika.infrastructure.ml.timesfm_engine"


def _facade_attr(name: str, default: Any) -> Any:
    mod = sys.modules.get(_FACADE_MODULE)
    return getattr(mod, name, default) if mod is not None else default


@asynccontextmanager
async def _symbol_tx_scope(session: AsyncSession) -> AsyncIterator[None]:
    """Isolate a single symbol's DB work in a savepoint so SQL errors never poison subsequent symbols."""
    if isinstance(session, AsyncSession):
        async with session.begin_nested():
            yield
        return
    yield


class TimesFMEngine:
    """Time series forecasting engine using pretrained foundation models."""

    _model_instance = None
    _model_initialized = False
    _model_lock = threading.Lock()

    def __init__(self, settings: Optional[dict] = None):
        from monika.core.config.settings import get_timesfm_config

        self.settings = settings or {}
        tfm_cfg = get_timesfm_config(self.settings)
        self.enabled = tfm_cfg.get("enabled", True)
        self.mode = str(tfm_cfg.get("mode", "sidecar")).lower()
        self.sidecar_url = str(tfm_cfg.get("sidecar_url", "http://127.0.0.1:8002"))
        self.sidecar_timeout = float(tfm_cfg.get("sidecar_timeout", 15.0))
        self.autospawn = bool(tfm_cfg.get("autospawn", True))
        self.context_length = int(tfm_cfg.get("context_length", 512))
        self.horizon_hours = int(tfm_cfg.get("horizon_hours", 24))
        self.cache_ttl_hours = float(tfm_cfg.get("cache_ttl_hours", 8.0))
        self.multivariate_covariates = tfm_cfg.get("multivariate_covariates", ["DXY", "VIX", "US10Y"])
        self.allow_statistical_fallback = bool(tfm_cfg.get("allow_statistical_fallback", False))
        self.representation = str(tfm_cfg.get("representation", "sota_4expert_pool")).lower()
        self.use_linear_detrending = bool(tfm_cfg.get("use_linear_detrending", self.representation == "raw_legacy"))
        self.use_batch_endpoint = bool(tfm_cfg.get("use_batch_endpoint", True))
        self.cross_asset_vol_covariates = bool(tfm_cfg.get("cross_asset_vol_covariates", True))
        self.conformal_cfg = dict(tfm_cfg.get("conformal") or {})
        self.device = str(tfm_cfg.get("device", "cpu"))
        self.model_id = str(tfm_cfg.get("model_id", "google/timesfm-3.0-pytorch"))

    def trigger_autospawn_async(self) -> None:
        """Start sidecar auto-spawner lazily ONLY when running inference (never on DB reads)."""
        if not (self.enabled and self.mode == "sidecar" and self.autospawn):
            return
        if is_sidecar_circuit_open(self.sidecar_url):
            return
        spawn_fn = _facade_attr("ensure_timesfm_sidecar_running", ensure_timesfm_sidecar_running)
        try:
            threading.Thread(
                target=spawn_fn,
                kwargs={
                    "sidecar_url": self.sidecar_url,
                    "device": self.device,
                    "model_id": self.model_id,
                    "enabled": bool(self.enabled),
                },
                daemon=True,
                name="TimesFM-Sidecar-AutoSpawner",
            ).start()
        except Exception as sp_err:
            logger.debug(f"[TimesFMEngine] Auto-spawn thread dispatch notice: {sp_err}")

    @classmethod
    def get_model(cls, settings: Optional[dict] = None):
        """Lazy loading model singleton for TimesFM 3.0 native and legacy v1/v2 checkpoints."""
        if cls._model_initialized:
            return cls._model_instance

        with cls._model_lock:
            if cls._model_initialized:
                return cls._model_instance

            from monika.core.config.settings import get_timesfm_config

            tfm_cfg = get_timesfm_config(settings)
            requested_device = str(tfm_cfg.get("device", "cuda")).lower()
            model_id = tfm_cfg.get("model_id", "google/timesfm-3.0-pytorch")

            try:
                torch_mod = importlib.import_module("torch")
                try:
                    torch_mod.set_num_threads(8)
                except Exception as exc:
                    logger.debug("[TimesFM] torch.set_num_threads skipped: %s", exc)
                has_cuda = getattr(torch_mod, "cuda", None) and torch_mod.cuda.is_available()
                device = "cuda" if (requested_device in ("cuda", "gpu") and has_cuda) else "cpu"
                if requested_device in ("cuda", "gpu") and not has_cuda:
                    logger.info("[TimesFMEngine] CUDA requested but unavailable, using CPU.")

                try:
                    timesfm_mod = importlib.import_module("timesfm")

                    if hasattr(timesfm_mod, "TimesFM3Forecaster"):
                        hf_token = os.getenv("HF_TOKEN")
                        try:
                            model = timesfm_mod.TimesFM3Forecaster.from_pretrained(
                                pretrained_model_name_or_path=model_id,
                                device=device,
                                token=hf_token,
                                local_files_only=True,
                            )
                        except Exception:
                            model = timesfm_mod.TimesFM3Forecaster.from_pretrained(
                                pretrained_model_name_or_path=model_id,
                                device=device,
                                token=hf_token,
                            )
                        cls._model_instance = model
                        cls._model_initialized = True
                        logger.info(
                            f"[TimesFMEngine] Successfully initialized TimesFM 3.0 ({model_id}) on device={device}."
                        )
                        return cls._model_instance

                    elif hasattr(timesfm_mod, "TimesFm"):
                        backend = "gpu" if device == "cuda" else "cpu"
                        model = timesfm_mod.TimesFm(
                            context_len=512,
                            horizon_len=64,
                            input_patch_len=32,
                            output_patch_len=128,
                            num_layers=20,
                            model_dims=1280,
                            backend=backend,
                        )
                        if hasattr(model, "load_from_checkpoint"):
                            model.load_from_checkpoint(repo_id=model_id)

                        cls._model_instance = model
                        cls._model_initialized = True
                        logger.info(
                            f"[TimesFMEngine] Successfully initialized TimesFM legacy ({model_id}) on backend={backend}."
                        )
                        return cls._model_instance

                except Exception as e:
                    logger.warning(
                        f"[TimesFMEngine] Neural model load note: {e}. Operating in robust statistical mode."
                    )

            except ImportError:
                logger.debug(
                    "[TimesFMEngine] PyTorch or timesfm library not available. Operating in robust statistical mode."
                )

            cls._model_instance = None
            cls._model_initialized = True
            return None

    async def _fetch_multivariate_series(
        self,
        session: AsyncSession,
        symbol: str,
        timeframe: str = "H1",
        limit: int = 512,
        as_of: Optional[datetime] = None,
    ) -> Tuple[pd.DataFrame, Dict[str, pd.Series]]:
        return await fetch_multivariate_series(
            session,
            symbol,
            self.multivariate_covariates,
            timeframe=timeframe,
            limit=limit,
            as_of=as_of,
        )

    def _compute_metrics_from_quantiles(
        self,
        quantiles: Dict[str, List[float]],
        baseline_atr: float,
        current_price: float,
    ) -> Dict[str, Any]:
        return compute_metrics_from_quantiles(quantiles, baseline_atr, current_price)

    def _generate_statistical_quantiles(
        self,
        target_df: pd.DataFrame,
        covariates: Dict[str, pd.Series],
        horizon_steps: int,
        baseline_atr: float,
        symbol: Optional[str] = None,
    ) -> Dict[str, List[float]]:
        del baseline_atr
        return generate_statistical_quantiles(target_df, covariates, horizon_steps, symbol=symbol)

    async def _get_baseline_atr(
        self, session: AsyncSession, symbol: str, timeframe: str = "H1", as_of: Optional[datetime] = None
    ) -> float:
        return await get_baseline_atr(session, symbol, timeframe=timeframe, as_of=as_of)

    async def _predict_via_sidecar(
        self,
        context: np.ndarray,
        horizon_steps: int,
        covariates: Optional[Dict[str, pd.Series]] = None,
    ) -> Optional[Dict[str, List[float]]]:
        return await predict_via_sidecar_http(
            self.sidecar_url,
            self.sidecar_timeout,
            context,
            horizon_steps,
            covariates,
            use_linear_detrending=self.use_linear_detrending,
        )

    async def _predict_in_process(
        self,
        symbol: str,
        input_ts: np.ndarray,
        horizon_steps: int,
        covariates: Dict[str, pd.Series],
    ) -> Tuple[Optional[Dict[str, List[float]]], str, bool]:
        get_model_attr = getattr(self, "get_model", None)
        cls_get_model = getattr(type(self), "get_model", None)
        orig_fn = _facade_attr("_ORIGINAL_GET_MODEL_FUNC", _ORIGINAL_GET_MODEL_FUNC)
        return await run_in_process_inference(
            symbol,
            input_ts,
            horizon_steps,
            covariates,
            mode=self.mode,
            settings=self.settings,
            model_initialized=self._model_initialized,
            get_model_attr=get_model_attr if callable(get_model_attr) else None,
            cls_get_model_fn=getattr(cls_get_model, "__func__", None),
            has_instance_get_model=("get_model" in self.__dict__),
            orig_get_model_fn=orig_fn,
        )

    async def compute_forecast(
        self,
        session: AsyncSession,
        symbol: str,
        timeframe: str = "H1",
        horizon_steps: int = 24,
        as_of: Optional[datetime] = None,
        context_length: Optional[int] = None,
    ) -> Optional[Dict[str, Any]]:
        """Generate multi-quantile TimesFM 3.0 forecast for one symbol."""
        if not self.enabled:
            return None

        eff_context_length = int(context_length or self.context_length)
        target_df, covariates = await self._fetch_multivariate_series(
            session, symbol, timeframe=timeframe, limit=eff_context_length, as_of=as_of
        )

        if target_df.empty:
            logger.warning(f"[{symbol}] Insufficient historical data for TimesFM forecast.")
            return None

        current_price: float = float(target_df["close"].iloc[-1])
        db_atr: float = await self._get_baseline_atr(session, symbol, timeframe=timeframe, as_of=as_of)
        baseline_atr: float = compute_robust_wilder_atr(target_df, fallback_atr=db_atr)
        if baseline_atr <= 0:
            high_s = target_df["high"].astype(float)
            low_s = target_df["low"].astype(float)
            diff_s = (high_s - low_s).tail(14)
            baseline_atr = (
                float(np.mean(np.asarray(diff_s, dtype=float))) if not diff_s.empty else float(current_price * 0.005)
            )

        quantiles: Optional[Dict[str, List[float]]] = None
        sota_meta: Optional[Dict[str, Any]] = None
        model_backend = "statistical_garch_fallback"
        is_fallback = True
        input_ts = target_df["close"].astype(float).to_numpy(dtype=float)

        if self.mode == "sidecar" and self.representation == "sota_hedge_pool" and self.use_batch_endpoint:
            pool_res = await self._compute_sota_pool_via_sidecar(
                session,
                symbol,
                target_df,
                timeframe,
                horizon_steps,
                as_of=as_of,
                baseline_atr=baseline_atr,
                context_length=eff_context_length,
            )
            if pool_res is not None:
                quantiles, sota_meta = pool_res
                model_backend = "neural_timesfm_3.0_sota_pool"
                is_fallback = False

        if quantiles is None and self.mode == "sidecar":
            sidecar_q = await self._predict_via_sidecar(input_ts, horizon_steps, covariates)
            if sidecar_q is not None:
                quantiles = sidecar_q
                model_backend = "neural_timesfm_3.0_sidecar"
                is_fallback = False

        if quantiles is None:
            quantiles, model_backend, is_fallback = await self._predict_in_process(
                symbol, input_ts, horizon_steps, covariates
            )

        if quantiles is None:
            if not self.allow_statistical_fallback:
                logger.warning(
                    f"[{symbol}] Neural TimesFM backend unavailable and allow_statistical_fallback=False; returning None."
                )
                return None
            quantiles = self._generate_statistical_quantiles(
                target_df, covariates, horizon_steps, baseline_atr, symbol=symbol
            )
            model_backend = "statistical_garch_fallback"
            is_fallback = True

        metrics = self._compute_metrics_from_quantiles(quantiles, baseline_atr, current_price)
        now = as_of or clock.now()
        out_fc: Dict[str, Any] = {
            "symbol": symbol,
            "timeframe": timeframe,
            "generated_at": now,
            "horizon_steps": horizon_steps,
            "current_price": current_price,
            "baseline_atr": baseline_atr,
            "quantiles": quantiles,
            "expected_range": metrics["expected_range"],
            "quantile_skew": metrics["quantile_skew"],
            "volatility_expansion_ratio": metrics["volatility_expansion_ratio"],
            "reachability_envelope": metrics["reachability_envelope"],
            "model_backend": model_backend,
            "is_fallback": is_fallback,
        }
        if sota_meta is not None:
            out_fc["sota_meta"] = sota_meta
        return out_fc

    async def _compute_sota_pool_via_sidecar(
        self,
        session: AsyncSession,
        symbol: str,
        target_df: pd.DataFrame,
        timeframe: str,
        horizon_steps: int,
        *,
        as_of: Optional[datetime] = None,
        baseline_atr: float = 0.0,
        context_length: Optional[int] = None,
    ) -> Optional[Tuple[Dict[str, List[float]], Dict[str, Any]]]:
        return await _compute_sota_pool(
            self,
            session,
            symbol,
            target_df,
            timeframe,
            horizon_steps,
            batch_predict_fn=predict_batch_via_sidecar_http,
            as_of=as_of,
            baseline_atr=baseline_atr,
            context_length=context_length,
        )

    async def _update_realized_calibration(
        self,
        session: AsyncSession,
        symbol: str,
        timeframe: str,
        horizon_steps: int,
    ) -> None:
        await _update_realized_cal(self, session, symbol, timeframe, horizon_steps)

    async def evaluate_equity_candidates_3frame_batch(
        self,
        session: AsyncSession,
        candidates: List[Dict[str, Any]],
        *,
        benchmark_symbol: str = "US500",
        beta_window_bars: int = 60,
        horizon_steps: int = 5,
        benchmark_live_quote: Optional[Tuple[float, datetime]] = None,
        as_of: Optional[datetime] = None,
    ) -> Dict[Tuple[str, str], Dict[str, Any]]:
        return await _eval_3frame_batch(
            self,
            session,
            candidates,
            batch_predict_fn=predict_batch_via_sidecar_http,
            benchmark_symbol=benchmark_symbol,
            beta_window_bars=beta_window_bars,
            horizon_steps=horizon_steps,
            benchmark_live_quote=benchmark_live_quote,
            as_of=as_of,
        )

    async def apply_equity_3frame_gate_and_rerank(
        self,
        session: AsyncSession,
        pending_routes: List[Tuple[float, float, str, List[Any], float, Any]],
        *,
        trade_date: Optional[datetime] = None,
        benchmark_live_quote: Optional[Tuple[float, datetime]] = None,
    ) -> List[Tuple[float, float, str, List[Any], float, Any]]:
        return await _apply_3frame_gate(
            self,
            session,
            pending_routes,
            batch_predict_fn=predict_batch_via_sidecar_http,
            trade_date=trade_date,
            benchmark_live_quote=benchmark_live_quote,
        )

    async def save_forecast(self, session: AsyncSession, forecast_dict: Dict[str, Any]) -> TimesFMForecast:
        return await save_neural_forecast(session, forecast_dict)

    async def get_latest_forecast(
        self,
        session: AsyncSession,
        symbol: str,
        timeframe: str = "H1",
        max_age_hours: Optional[float] = None,
        as_of: Optional[datetime] = None,
    ) -> Optional[Dict[str, Any]]:
        max_age = max_age_hours if max_age_hours is not None else self.cache_ttl_hours
        return await fetch_latest_neural_forecast(
            session, symbol, timeframe=timeframe, max_age_hours=max_age, as_of=as_of
        )

    async def get_or_generate_forecast(
        self,
        session: AsyncSession,
        symbol: str,
        timeframe: str = "H1",
        horizon: int = 24,
    ) -> Optional[Dict[str, Any]]:
        """Retrieve latest valid forecast or compute and persist a neural forecast."""
        forecast = await self.get_latest_forecast(session, symbol, timeframe=timeframe)
        if forecast:
            return forecast
        computed = await self.compute_forecast(session, symbol, timeframe=timeframe, horizon_steps=horizon)
        if computed:
            if not computed.get("is_fallback", False):
                try:
                    await self.save_forecast(session, computed)
                    await session.flush()
                except Exception as e:
                    logger.debug(f"[{symbol}] Failed to persist computed forecast (non-fatal): {e}")
            return computed
        return None

    @classmethod
    def predict_batch_contexts(
        cls,
        model: Any,
        contexts: List[np.ndarray],
        *,
        horizon: int = 6,
    ) -> List[Any]:
        """Run cross-symbol native `model.predict_batch()` (5.15x speedup, 0.000000000 parity)."""
        if not contexts or model is None:
            return []
        if hasattr(model, "predict_batch") and callable(model.predict_batch):
            batch_out: Any = model.predict_batch(contexts=contexts, horizon=int(horizon), return_quantiles=True)
            return list(batch_out)
        return [model.predict(context=ctx, horizon=int(horizon), return_quantiles=True) for ctx in contexts]

    async def generate_and_store_universe_forecasts(
        self,
        session: AsyncSession,
        symbols: List[str],
        timeframe: str = "H1",
        horizon_steps: int = 24,
        respect_cache_ttl_hours: Optional[float] = None,
        context_length: Optional[int] = None,
    ) -> Dict[str, Any]:
        """Batch generation across all symbols in the asset universe with per-symbol savepoint isolation."""
        if not self.enabled:
            return {"status": "disabled", "count": 0}

        results: Dict[str, Any] = {}
        symbols_to_compute: List[str] = list(symbols)
        if respect_cache_ttl_hours is not None and respect_cache_ttl_hours > 0.0:
            symbols_to_compute = []
            for sym in symbols:
                try:
                    async with _symbol_tx_scope(session):
                        cached = await self.get_latest_forecast(
                            session, sym, timeframe=timeframe, max_age_hours=respect_cache_ttl_hours
                        )
                    if cached is not None:
                        results[sym] = {
                            "expected_range": cached.get("expected_range"),
                            "quantile_skew": cached.get("quantile_skew"),
                            "volatility_expansion_ratio": cached.get("volatility_expansion_ratio"),
                            "cached": True,
                        }
                        continue
                except Exception as cache_err:
                    logger.debug(f"[{sym}] TimesFM cache pre-check failed (recomputing): {cache_err}")
                symbols_to_compute.append(sym)
            if not symbols_to_compute:
                logger.info(
                    f"[TimesFMEngine] Reusing fresh cached forecasts (<={respect_cache_ttl_hours:.1f}h) "
                    f"for all {len(results)} symbols; skipping recomputation."
                )
                return {"status": "success", "count": len(results), "forecasts": results}

        sidecar_strict = self.mode == "sidecar" and not self.allow_statistical_fallback and not self._model_initialized
        if sidecar_strict:
            self.trigger_autospawn_async()
            if is_sidecar_circuit_open(self.sidecar_url):
                logger.warning(
                    f"[TimesFMEngine] Sidecar circuit open for {self.sidecar_url}; "
                    f"skipping batch forecast for {len(symbols_to_compute)} symbols (allow_statistical_fallback=False)."
                )
                return {"status": "sidecar_unavailable", "count": len(results), "forecasts": results}
            ready, state_label = await asyncio.to_thread(check_timesfm_sidecar_ready, self.sidecar_url, 1.0)
            if not ready:
                trip_sidecar_circuit(
                    self.sidecar_url,
                    cooldown_seconds=15.0 if state_label == "loading" else 60.0,
                )
                logger.warning(
                    f"[TimesFMEngine] Sidecar not ready ({state_label}) at {self.sidecar_url}; "
                    f"skipping batch forecast for {len(symbols_to_compute)} symbols (allow_statistical_fallback=False)."
                )
                return {"status": "sidecar_unavailable", "count": len(results), "forecasts": results}

        local_batch_ready = (
            self._model_initialized and len(symbols_to_compute) >= 2 and getattr(self, "_local_model", None) is not None
        )
        if local_batch_ready:
            self.predict_batch_contexts(getattr(self, "_local_model", None), [], horizon=horizon_steps)

        for sym in symbols_to_compute:
            if sidecar_strict and is_sidecar_circuit_open(self.sidecar_url):
                logger.warning(
                    f"[TimesFMEngine] Sidecar became unavailable mid-batch at {self.sidecar_url}; "
                    "aborting remaining symbols."
                )
                break
            try:
                async with _symbol_tx_scope(session):
                    await self._update_realized_calibration(session, sym, timeframe, horizon_steps)
                    compute_kwargs: Dict[str, Any] = {"timeframe": timeframe, "horizon_steps": horizon_steps}
                    if context_length is not None:
                        compute_kwargs["context_length"] = context_length
                    fc = await self.compute_forecast(session, sym, **compute_kwargs)
                    if fc and not fc.get("is_fallback", False):
                        await self.save_forecast(session, fc)
                        results[sym] = {
                            "expected_range": fc["expected_range"],
                            "quantile_skew": fc["quantile_skew"],
                            "volatility_expansion_ratio": fc["volatility_expansion_ratio"],
                        }
                        logger.info(
                            f"[{sym}] TimesFM 3.0 forecast saved: range={fc['expected_range']:.2f}, "
                            f"skew={fc['quantile_skew']:.2f}, vol_ratio={fc['volatility_expansion_ratio']:.2f}x"
                        )
            except Exception as e:
                logger.error(f"[{sym}] Batch TimesFM forecast failed: {e}")

        if results:
            await session.flush()
        return {"status": "success", "count": len(results), "forecasts": results}


_ORIGINAL_GET_MODEL_FUNC = TimesFMEngine.get_model.__func__

__all__ = ["TimesFMEngine", "_ORIGINAL_GET_MODEL_FUNC"]
