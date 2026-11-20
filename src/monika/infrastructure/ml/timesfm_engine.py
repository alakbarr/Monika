# ==============================================================================
# File: indicators/timesfm_engine.py
# ==============================================================================

"""
TimesFM Multivariate Forecasting Engine.

Time series inference engine based on TimesFM:
- Consumes multivariate sequences: Target OHLCV + Macro Covariates (DXY, US10Y, Oil).
- Produces continuous multi-quantile projections (Q10 to Q90) across a 24-step horizon.
- Computes analytical metrics: Expected Range, Quantile Skew, Volatility Expansion Ratio.
- Persists forecast records to the `timesfm_forecasts` database table.
- Fail-safe: Graceful fallback when model dependencies or weights are uninitialized.
"""

import asyncio
import importlib
import json
import logging
import math
import os
import threading
from datetime import datetime, timedelta, timezone
from typing import Any, Dict, List, Optional, Tuple

import numpy as np
import pandas as pd
from pathlib import Path
from sqlalchemy import desc, select
from sqlalchemy.ext.asyncio import AsyncSession

import monika.core.primitives.clock as clock
from monika.core.paths import get_data_dir
from monika.infrastructure.database.models import (
    DXYData,
    PriceOHLCV,
    TechnicalIndicator,
    TimesFMForecast,
    TreasuryYield,
)
from monika.infrastructure.network.http_client_factory import HttpClientFactory, assert_loopback_url

logger = logging.getLogger("TradingAgent.TimesFMEngine")

_SIDECAR_SPAWN_LOCK = threading.Lock()
_LAST_SIDECAR_SPAWN_TS: float = 0.0
_SIDECAR_SPAWN_COOLDOWN_SECONDS: float = 60.0
_ORIGINAL_GET_MODEL_FUNC: Any = None


def get_timesfm_run_dir() -> Path:
    """Return runtime directory for TimesFM sidecar PID/token state."""
    return get_data_dir() / "run" / "timesfm"


def get_timesfm_sidecar_token() -> Optional[str]:
    """Read TimesFM sidecar per-boot bearer token from env override or 0o600 runtime file."""
    env_tok = os.environ.get("MONIKA_TIMESFM_TOKEN", "").strip()
    if env_tok:
        return env_tok
    token_path = get_timesfm_run_dir() / ".sidecar_token"
    try:
        if token_path.is_file():
            tok = token_path.read_text(encoding="utf-8").strip()
            return tok or None
    except OSError:
        return None
    return None


def check_timesfm_sidecar_health(sidecar_url: str = "http://127.0.0.1:8002", timeout: float = 1.0) -> bool:
    """Quick synchronous loopback-validated health check for TimesFM sidecar microservice."""
    try:
        import urllib.request

        assert_loopback_url(sidecar_url)
        url = sidecar_url.rstrip("/") + "/health"
        req = urllib.request.Request(url, headers={"User-Agent": "Monika-TimesFM-Probe/1.0"})
        with urllib.request.urlopen(req, timeout=timeout) as resp:
            return resp.status == 200
    except Exception:
        return False


def ensure_timesfm_sidecar_running(
    sidecar_url: str = "http://127.0.0.1:8002",
    wait_seconds: float = 5.0,
    device: str = "cpu",
    model_id: str = "google/timesfm-3.0-pytorch",
    force_in_test: bool = False,
    enabled: bool = True,
) -> bool:
    """
    Ensure the local TimesFM 3.0 Sidecar microservice is running.
    If offline, automatically spawns `scripts/timesfm_sidecar.py` in the background
    with --parent-pid to guarantee clean automatic lifecycle management.
    """
    import subprocess
    import sys
    import time
    import urllib.parse

    global _LAST_SIDECAR_SPAWN_TS

    if not enabled:
        return False

    try:
        assert_loopback_url(sidecar_url)
    except Exception as exc:
        logger.warning(f"[TimesFMEngine] Non-loopback sidecar URL rejected: {exc}")
        return False

    if not force_in_test and (("pytest" in sys.modules) or ("PYTEST_CURRENT_TEST" in os.environ)):
        return False

    observed_spawn_ts = _LAST_SIDECAR_SPAWN_TS
    if check_timesfm_sidecar_health(sidecar_url, timeout=0.8):
        return True

    from monika.core.paths import get_repo_root

    repo_root = get_repo_root()
    script_path = repo_root / "scripts" / "timesfm_sidecar.py"
    if not script_path.exists():
        logger.warning(f"[TimesFMEngine] Sidecar script not found at {script_path}")
        return False

    parsed_url = urllib.parse.urlparse(sidecar_url)
    sidecar_host = parsed_url.hostname or "127.0.0.1"
    sidecar_port = str(parsed_url.port or 8002)

    python_exe = sys.executable or "python"
    current_pid = os.getpid()
    cmd = [
        python_exe,
        str(script_path),
        "--host",
        sidecar_host,
        "--port",
        sidecar_port,
        "--device",
        device,
        "--model-id",
        model_id,
        "--parent-pid",
        str(current_pid),
    ]

    with _SIDECAR_SPAWN_LOCK:
        if _LAST_SIDECAR_SPAWN_TS != observed_spawn_ts and check_timesfm_sidecar_health(sidecar_url, timeout=0.5):
            return True
        now_mono = time.monotonic()
        if (
            not force_in_test
            and _LAST_SIDECAR_SPAWN_TS > 0.0
            and (now_mono - _LAST_SIDECAR_SPAWN_TS) < _SIDECAR_SPAWN_COOLDOWN_SECONDS
        ):
            logger.debug("[TimesFMEngine] Sidecar spawn throttled within cooldown window.")
            return False
        _LAST_SIDECAR_SPAWN_TS = now_mono

        logger.info(f"[TimesFMEngine] Auto-spawning TimesFM 3.0 Sidecar in background (parent_pid={current_pid})...")

        try:
            if os.name == "nt":
                CREATE_NEW_PROCESS_GROUP = 0x00000200
                DETACHED_PROCESS = 0x00000008
                subprocess.Popen(
                    cmd,
                    creationflags=CREATE_NEW_PROCESS_GROUP | DETACHED_PROCESS,
                    stdout=subprocess.DEVNULL,
                    stderr=subprocess.DEVNULL,
                    stdin=subprocess.DEVNULL,
                    cwd=str(repo_root),
                )
            else:
                subprocess.Popen(
                    cmd,
                    stdout=subprocess.DEVNULL,
                    stderr=subprocess.DEVNULL,
                    stdin=subprocess.DEVNULL,
                    start_new_session=True,
                    cwd=str(repo_root),
                )

            start_wait = time.perf_counter()
            while time.perf_counter() - start_wait < wait_seconds:
                time.sleep(0.5)
                if check_timesfm_sidecar_health(sidecar_url, timeout=0.5):
                    logger.info("[TimesFMEngine] TimesFM 3.0 Sidecar is alive and healthy.")
                    return True
        except Exception as e:
            logger.warning(f"[TimesFMEngine] Failed to auto-spawn TimesFM sidecar: {e}")

    return False


class TimesFMEngine:
    """
    Time series forecasting engine using pretrained foundation models.
    """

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
        self.sidecar_timeout = float(tfm_cfg.get("sidecar_timeout", 3.0))
        self.autospawn = bool(tfm_cfg.get("autospawn", True))
        self.context_length = int(tfm_cfg.get("context_length", 512))
        self.horizon_hours = int(tfm_cfg.get("horizon_hours", 24))
        self.cache_ttl_hours = float(tfm_cfg.get("cache_ttl_hours", 8.0))
        self.multivariate_covariates = tfm_cfg.get("multivariate_covariates", ["DXY", "US10Y", "XTIUSD"])
        self.allow_statistical_fallback = bool(tfm_cfg.get("allow_statistical_fallback", False))

        if self.enabled and self.mode == "sidecar" and self.autospawn:
            try:
                threading.Thread(
                    target=ensure_timesfm_sidecar_running,
                    kwargs={
                        "sidecar_url": self.sidecar_url,
                        "device": str(tfm_cfg.get("device", "cpu")),
                        "model_id": str(tfm_cfg.get("model_id", "google/timesfm-3.0-pytorch")),
                        "enabled": bool(self.enabled),
                    },
                    daemon=True,
                    name="TimesFM-Sidecar-AutoSpawner",
                ).start()
            except Exception as sp_err:
                logger.debug(f"[TimesFMEngine] Auto-spawn thread dispatch notice: {sp_err}")

    @classmethod
    def get_model(cls, settings: Optional[dict] = None):
        """
        Lazy loading model singleton sesuai spesifikasi resmi Google Research TimesFM 3.0.
        Mendukung TimesFM3Forecaster (v3.0.1) native dan legacy v1/v2 checkpoint.
        Thread-safe via double-checked locking.
        """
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
                # Zen 4 CPU multi-threading optimization for AMD Ryzen 7 8845HS (8 physical cores)
                try:
                    torch_mod.set_num_threads(8)
                except Exception:
                    pass
                has_cuda = getattr(torch_mod, "cuda", None) and torch_mod.cuda.is_available()
                device = "cuda" if (requested_device in ("cuda", "gpu") and has_cuda) else "cpu"
                if requested_device in ("cuda", "gpu") and not has_cuda:
                    logger.info("[TimesFMEngine] CUDA requested but unavailable, using CPU.")

                try:
                    timesfm_mod = importlib.import_module("timesfm")

                    # Approach 1: SOTA Google TimesFM 3.0 Native Forecaster (from_pretrained)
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

                    # Approach 2: Legacy TimesFm v1/v2 compatibility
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
        """
        Mengambil deret waktu target OHLCV dan kovariat eksternal (DXY, Yields, Correlated pairs).
        """
        now = as_of or clock.now()
        stmt = (
            select(PriceOHLCV)
            .where(PriceOHLCV.symbol == symbol, PriceOHLCV.timeframe == timeframe)
            .where(PriceOHLCV.timestamp <= now)
            .order_by(PriceOHLCV.timestamp.desc())
            .limit(limit)
        )
        res = await session.execute(stmt)
        target_rows = list(reversed(res.scalars().all()))

        if not target_rows or len(target_rows) < 30:
            return pd.DataFrame(), {}

        target_df = pd.DataFrame(
            [
                {
                    "timestamp": r.timestamp,
                    "open": r.open,
                    "high": r.high,
                    "low": r.low,
                    "close": r.close,
                    "volume": r.volume or 0.0,
                }
                for r in target_rows
            ]
        ).set_index("timestamp")

        # Fetch kovariat makro
        covariates = {}
        for cov_name in self.multivariate_covariates:
            if cov_name == symbol:
                continue
            cov_stmt = (
                select(PriceOHLCV.timestamp, PriceOHLCV.close)
                .where(PriceOHLCV.symbol == cov_name, PriceOHLCV.timeframe == timeframe)
                .where(PriceOHLCV.timestamp <= now)
                .order_by(PriceOHLCV.timestamp.desc())
                .limit(limit)
            )
            c_res = await session.execute(cov_stmt)
            c_rows = list(reversed(c_res.all()))
            if c_rows and len(c_rows) >= 20:
                s = pd.Series({r[0]: r[1] for r in c_rows})
                # Causal forward-fill only (no backward-fill future look-ahead)
                covariates[cov_name] = s.reindex(target_df.index).ffill()

        return target_df, covariates

    def _compute_metrics_from_quantiles(
        self,
        quantiles: Dict[str, List[float]],
        baseline_atr: float,
        current_price: float,
    ) -> Dict[str, Any]:
        """
        Menghitung metrik analitis turunan dari matriks 9 kuantil:
        - expected_range = Q90[-1] - Q10[-1]
        - quantile_skew = ((Q90[-1] - Q50[-1]) - (Q50[-1] - Q10[-1])) / max(1e-6, expected_range)
        - volatility_expansion_ratio = expected_range / max(1e-6, baseline_atr * math.sqrt(24))
        """
        q10_last = quantiles["q10"][-1]
        q50_last = quantiles["q50"][-1]
        q90_last = quantiles["q90"][-1]

        raw_spread = q90_last - q10_last
        min_spread = max(1e-4, baseline_atr * 0.2 if baseline_atr > 0 else current_price * 0.001)
        expected_range = max(min_spread, raw_spread)

        upside_diff = q90_last - q50_last
        downside_diff = q50_last - q10_last
        quantile_skew = round((upside_diff - downside_diff) / max(1e-6, expected_range), 4)

        # Baseline expected move 24h ~ ATR_14 * sqrt(24) if H1, or ATR * 2.8
        expected_24h_atr = baseline_atr * 2.8 if baseline_atr > 0 else (current_price * 0.01)
        vol_expansion = round(expected_range / max(1e-6, expected_24h_atr), 3)

        # Bangun ringkasan envelope per interval waktu
        horizon_len = len(quantiles["q50"])
        envelope = []
        for i in range(horizon_len):
            envelope.append(
                {
                    "step": i + 1,
                    "q10": round(quantiles["q10"][i], 5),
                    "q30": round(quantiles["q30"][i], 5),
                    "q50": round(quantiles["q50"][i], 5),
                    "q70": round(quantiles["q70"][i], 5),
                    "q90": round(quantiles["q90"][i], 5),
                }
            )

        return {
            "expected_range": round(expected_range, 5),
            "quantile_skew": quantile_skew,
            "volatility_expansion_ratio": vol_expansion,
            "reachability_envelope": envelope,
        }

    def _generate_statistical_quantiles(
        self,
        target_df: pd.DataFrame,
        covariates: Dict[str, pd.Series],
        horizon_steps: int,
        baseline_atr: float,
        symbol: Optional[str] = None,
    ) -> Dict[str, List[float]]:
        """
        Multivariate statistical quantile generator (Empirical GARCH/Jump-Diffusion).
        Menjadi fallback yang solid dan deterministik saat model neural belum ter-download.
        """
        close_series = target_df["close"].astype(float)
        current_price: float = float(close_series.iloc[-1])
        close_vals: np.ndarray = np.asarray(close_series.to_numpy(dtype=float), dtype=float)
        if len(close_vals) < 2 or (close_vals <= 0).any():
            returns = np.array([0.0])
        else:
            returns = np.diff(np.log(close_vals))

        # Drift & Volatilitas lokal
        vol: float = (
            float(np.std(returns[-48:]))
            if len(returns) >= 48
            else (float(np.std(returns)) if len(returns) > 5 else 0.005)
        )
        # Efek multivariat: jika kovariat makro (mis. DXY) memiliki korelasi kuat
        macro_bias_drift: float = 0.0
        if covariates is not None and len(covariates) > 0:
            for cov_name, s in covariates.items():
                cov_s = s.dropna().astype(float)
                if len(cov_s) >= 20:
                    cov_vals: np.ndarray = cov_s.to_numpy(dtype=float)
                    cov_ret = np.diff(np.log(cov_vals[-20:]))
                    if len(cov_ret) > 5:
                        cov_trend: float = float(np.mean(cov_ret))
                        if "DXY" in cov_name:
                            # Tentukan orientasi DXY terhadap symbol (base vs quote currency)
                            is_usd_base = False
                            is_usd_quote = False
                            if symbol:
                                try:
                                    from monika.domain.market.instrument_identity import resolve_instrument_identity

                                    ident = resolve_instrument_identity(symbol)
                                    is_usd_base = ident.base_currency == "USD"
                                    is_usd_quote = ident.quote_currency == "USD"
                                except Exception:
                                    pass
                            if is_usd_base:
                                macro_bias_drift += cov_trend * 0.3
                            elif is_usd_quote:
                                macro_bias_drift -= cov_trend * 0.3
                            else:
                                macro_bias_drift -= cov_trend * 0.3
                        else:
                            macro_bias_drift += cov_trend * 0.1

        # Standard normal quantiles: Q10 (-1.282), Q20 (-0.842), Q30 (-0.524), Q40 (-0.253),
        # Q50 (0.0), Q60 (+0.253), Q70 (+0.524), Q80 (+0.842), Q90 (+1.282)
        z_scores: Dict[str, float] = {
            "q10": -1.282,
            "q20": -0.842,
            "q30": -0.524,
            "q40": -0.253,
            "q50": 0.0,
            "q60": 0.253,
            "q70": 0.524,
            "q80": 0.842,
            "q90": 1.282,
        }

        quantiles: Dict[str, List[float]] = {k: [] for k in z_scores}
        recent_returns = returns[-20:] if len(returns) >= 20 else returns
        smoothed_return = float(np.mean(recent_returns)) if len(recent_returns) > 0 else 0.0
        drift_rate: float = float(smoothed_return * 0.15 + macro_bias_drift * 0.2)

        for step in range(1, horizon_steps + 1):
            t_factor: float = math.sqrt(step)
            cum_drift: float = drift_rate * step
            for q_name, z in z_scores.items():
                price_q: float = float(current_price * math.exp(cum_drift + z * vol * t_factor))
                quantiles[q_name].append(round(price_q, 5))

        return quantiles

    async def _get_baseline_atr(
        self, session: AsyncSession, symbol: str, timeframe: str = "H1", as_of: Optional[datetime] = None
    ) -> float:
        """Mengambil ATR_14 terbaru untuk normalisasi ekspansi volatilitas."""
        eff_as_of = as_of or clock.get_simulated_now() or clock.now()
        stmt = select(TechnicalIndicator).where(
            TechnicalIndicator.symbol == symbol,
            TechnicalIndicator.timeframe == timeframe,
            TechnicalIndicator.indicator_name == "ATR_14",
            TechnicalIndicator.timestamp <= eff_as_of,
        )
        stmt = stmt.order_by(desc(TechnicalIndicator.timestamp)).limit(1)
        row = (await session.execute(stmt)).scalar_one_or_none()
        if row and row.value_json:
            try:
                data = json.loads(row.value_json)
                if isinstance(data, (int, float)):
                    return float(data)
                if isinstance(data, dict):
                    return float(data.get("atr", data.get("value", 0.0)))
            except Exception:
                pass
        return 0.0

    async def _predict_via_sidecar(
        self,
        context: np.ndarray,
        horizon_steps: int,
        covariates: Optional[Dict[str, pd.Series]] = None,
    ) -> Optional[Dict[str, List[float]]]:
        """
        Call isolated out-of-process TimesFM 3.0 HTTP microservice.
        Returns 9-quantile dictionary or None if unreachable/error.
        """
        import aiohttp

        url = self.sidecar_url.rstrip("/") + "/predict"
        try:
            assert_loopback_url(url)
        except Exception as exc:
            logger.warning(f"[TimesFMEngine] Refusing non-loopback sidecar URL: {exc}")
            return None

        payload: Dict[str, Any] = {
            "context": [float(v) for v in context],
            "horizon": horizon_steps,
            "return_quantiles": True,
        }
        if covariates:
            covar_dict = {
                col: [float(v) for v in s.dropna().astype(float)] for col, s in covariates.items() if col != "timestamp"
            }
            if covar_dict:
                payload["past_only_covariates"] = covar_dict

        headers: Dict[str, str] = {}
        token = get_timesfm_sidecar_token()
        if token:
            headers["Authorization"] = f"Bearer {token}"

        try:
            timeout = aiohttp.ClientTimeout(total=self.sidecar_timeout)
            client = await HttpClientFactory.get_instance().get_local_session()
            async with client.post(url, json=payload, headers=headers, timeout=timeout) as resp:
                if resp.status == 200:
                    data = await resp.json()
                    raw_q = data.get("quantiles")
                    if isinstance(raw_q, dict) and "q50" in raw_q:
                        return raw_q
                    elif isinstance(raw_q, list):
                        q_arr = np.asarray(raw_q)
                        shape = getattr(q_arr, "shape", ())
                        if len(shape) == 2 and shape[1] >= 9:
                            return {f"q{d * 10}": [float(val) for val in q_arr[:, d - 1]] for d in range(1, 10)}
                else:
                    text_err = await resp.text()
                    logger.warning(f"[TimesFMEngine] Sidecar returned status {resp.status}: {text_err}")
        except Exception as e:
            logger.debug(f"[TimesFMEngine] Sidecar request failed: {e}.")
        return None

    async def compute_forecast(
        self,
        session: AsyncSession,
        symbol: str,
        timeframe: str = "H1",
        horizon_steps: int = 24,
        as_of: Optional[datetime] = None,
    ) -> Optional[Dict[str, Any]]:
        """
        Menghasilkan proyeksi kuantil TimesFM 3.0 untuk 1 simbol dan horizon_steps ke depan.
        """
        if not self.enabled:
            return None

        target_df, covariates = await self._fetch_multivariate_series(
            session, symbol, timeframe=timeframe, limit=self.context_length, as_of=as_of
        )

        if target_df.empty:
            logger.warning(f"[{symbol}] Insufficient historical data for TimesFM forecast.")
            return None

        current_price: float = float(target_df["close"].iloc[-1])
        baseline_atr: float = await self._get_baseline_atr(session, symbol, timeframe=timeframe, as_of=as_of)
        if baseline_atr <= 0:
            high_s = target_df["high"].astype(float)
            low_s = target_df["low"].astype(float)
            diff_s = (high_s - low_s).tail(14)
            baseline_atr = (
                float(np.mean(np.asarray(diff_s, dtype=float))) if not diff_s.empty else float(current_price * 0.005)
            )

        quantiles: Optional[Dict[str, List[float]]] = None
        model_backend = "statistical_garch_fallback"
        is_fallback = True
        input_ts = target_df["close"].astype(float).to_numpy(dtype=float)

        # Mode 1: Isolated Out-of-Process Sidecar (Default - ultra-lightweight daemon)
        if self.mode == "sidecar":
            sidecar_q = await self._predict_via_sidecar(input_ts, horizon_steps, covariates)
            if sidecar_q is not None:
                quantiles = sidecar_q
                model_backend = "neural_timesfm_3.0_sidecar"
                is_fallback = False

        # Mode 2: In-Process PyTorch/TimesFM (Fallback or explicit in_process mode)
        if quantiles is None:
            model = None
            get_model_attr = getattr(self, "get_model", None)
            cls_get_model = getattr(type(self), "get_model", None)
            has_custom_get_model = ("get_model" in self.__dict__) or (
                _ORIGINAL_GET_MODEL_FUNC is not None
                and getattr(cls_get_model, "__func__", None) is not _ORIGINAL_GET_MODEL_FUNC
            )
            if self.mode == "in_process" or has_custom_get_model or self._model_initialized:
                if has_custom_get_model or self._model_initialized:
                    model = get_model_attr(self.settings) if callable(get_model_attr) else None
                else:
                    model = await asyncio.to_thread(self.get_model, self.settings)

            if model is not None:
                try:
                    predict_fn = getattr(model, "predict", None)
                    forecast_fn = getattr(model, "forecast", None)
                    if callable(predict_fn):
                        predict_kwargs: Dict[str, Any] = {
                            "context": input_ts,
                            "horizon": horizon_steps,
                            "return_quantiles": True,
                        }
                        if isinstance(covariates, dict) and covariates:
                            covar_dict = {
                                col: s.astype(float).to_numpy(dtype=float)
                                for col, s in covariates.items()
                                if col != "timestamp"
                            }
                            if covar_dict:
                                predict_kwargs["past_only_covariates"] = covar_dict

                        try:
                            output = await asyncio.to_thread(predict_fn, **predict_kwargs)
                        except TypeError:
                            output = await asyncio.to_thread(
                                predict_fn,
                                context=input_ts,
                                horizon=horizon_steps,
                                return_quantiles=True,
                            )
                        raw_out_q = getattr(output, "quantiles", None) if output is not None else None
                        if raw_out_q is not None:
                            q_arr = np.asarray(raw_out_q)
                            if q_arr.shape[1] >= 9 and float(np.mean(q_arr[:, -1] - q_arr[:, 0])) > 1e-4:
                                quantiles = {
                                    f"q{(idx + 1) * 10}": [float(val) for val in q_arr[:, idx]]
                                    for idx in range(min(9, q_arr.shape[1]))
                                }
                                model_backend = "neural_timesfm_3.0"
                                is_fallback = False
                    elif callable(forecast_fn):
                        try:
                            preds = await asyncio.to_thread(forecast_fn, [input_ts], freq=[0])
                        except TypeError:
                            preds = await asyncio.to_thread(forecast_fn, [input_ts], horizon=horizon_steps)

                        if isinstance(preds, (list, tuple)) and len(preds) >= 2:
                            raw_quantiles = preds[1]
                            quantiles = {
                                f"q{d * 10}": [float(val) for val in raw_quantiles[0, :, d - 1]] for d in range(1, 10)
                            }
                            model_backend = "neural_timesfm_legacy"
                            is_fallback = False
                except Exception as infer_err:
                    logger.error(f"[{symbol}] In-process TimesFM forward pass error: {infer_err}. Using fallback.")

        # Fail-closed neural policy: statistical GARCH synthesis requires explicit opt-in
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
        forecast_result = {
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

        return forecast_result

    async def save_forecast(self, session: AsyncSession, forecast_dict: Dict[str, Any]) -> TimesFMForecast:
        """Menyimpan hasil proyeksi kuantil TimesFM neural ke database (fail-closed terhadap data fallback)."""
        if bool(forecast_dict.get("is_fallback", False)):
            raise ValueError("Refusing to persist synthetic statistical fallback TimesFM forecast (is_fallback=True).")

        gen_time = forecast_dict.get("generated_at") or clock.now()
        if isinstance(gen_time, str):
            gen_time = datetime.fromisoformat(gen_time.replace("Z", "+00:00"))

        record = TimesFMForecast(
            symbol=forecast_dict["symbol"],
            timeframe=forecast_dict.get("timeframe", "H1"),
            generated_at=gen_time,
            horizon_steps=forecast_dict.get("horizon_steps", 24),
            quantiles_json=json.dumps(forecast_dict["quantiles"]),
            expected_range=float(forecast_dict["expected_range"]),
            quantile_skew=float(forecast_dict["quantile_skew"]),
            volatility_expansion_ratio=float(forecast_dict["volatility_expansion_ratio"]),
            reachability_envelope=json.dumps(forecast_dict.get("reachability_envelope", [])),
            model_backend=forecast_dict.get("model_backend", "neural_timesfm_3.0"),
            is_fallback=False,
        )
        session.add(record)
        await session.flush()
        return record

    async def get_latest_forecast(
        self,
        session: AsyncSession,
        symbol: str,
        timeframe: str = "H1",
        max_age_hours: Optional[float] = None,
        as_of: Optional[datetime] = None,
    ) -> Optional[Dict[str, Any]]:
        """
        Mengambil proyeksi TimesFM neural terbaru dari database yang masih valid (belum basi).
        Mendukung as_of point-in-time filtering untuk mencegah look-ahead bias dalam backtest.
        """
        max_age = max_age_hours if max_age_hours is not None else self.cache_ttl_hours
        ref_time = as_of if as_of is not None else clock.now()
        cutoff = ref_time - timedelta(hours=max_age)

        stmt = (
            select(TimesFMForecast)
            .where(TimesFMForecast.symbol == symbol, TimesFMForecast.timeframe == timeframe)
            .where(TimesFMForecast.is_fallback.is_(False))
            .where(TimesFMForecast.generated_at >= cutoff)
            .where(TimesFMForecast.generated_at <= ref_time)
            .order_by(desc(TimesFMForecast.generated_at))
            .limit(1)
        )
        exec_res = await session.execute(stmt)
        record = None
        if hasattr(exec_res, "scalar_one_or_none"):
            record = exec_res.scalar_one_or_none()
            if asyncio.iscoroutine(record):
                record = await record
        if not record or not hasattr(record, "quantiles_json") or getattr(record, "is_fallback", False) is True:
            return None

        try:
            quantiles = json.loads(record.quantiles_json)
            envelope = json.loads(record.reachability_envelope) if record.reachability_envelope else []
            return {
                "id": record.id,
                "symbol": record.symbol,
                "timeframe": record.timeframe,
                "generated_at": record.generated_at,
                "horizon_steps": record.horizon_steps,
                "quantiles": quantiles,
                "expected_range": record.expected_range,
                "quantile_skew": record.quantile_skew,
                "volatility_expansion_ratio": record.volatility_expansion_ratio,
                "reachability_envelope": envelope,
                "model_backend": getattr(record, "model_backend", "neural_timesfm_3.0"),
                "is_fallback": False,
            }
        except Exception as e:
            logger.error(f"[{symbol}] Failed to parse stored TimesFM forecast: {e}")
            return None

    async def get_or_generate_forecast(
        self,
        session: AsyncSession,
        symbol: str,
        timeframe: str = "H1",
        horizon: int = 24,
    ) -> Optional[Dict[str, Any]]:
        """Mengambil proyeksi terbaru atau langsung komputasi & simpan jika neural forecast tersedia."""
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

    async def generate_and_store_universe_forecasts(
        self,
        session: AsyncSession,
        symbols: List[str],
        timeframe: str = "H1",
        horizon_steps: int = 24,
    ) -> Dict[str, Any]:
        """
        Batch generation untuk seluruh simbol di asset universe pada siklus analisis (CycleScheduler).
        """
        if not self.enabled:
            return {"status": "disabled", "count": 0}

        results = {}
        for sym in symbols:
            try:
                fc = await self.compute_forecast(session, sym, timeframe=timeframe, horizon_steps=horizon_steps)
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

        await session.flush()
        return {"status": "success", "count": len(results), "forecasts": results}


_ORIGINAL_GET_MODEL_FUNC = TimesFMEngine.get_model.__func__
