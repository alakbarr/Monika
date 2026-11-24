"""Full-coverage unit tests for application/calibration modules."""

from __future__ import annotations

import json
from datetime import UTC, datetime, timedelta
from typing import Any, Optional, Sequence

import pytest

from monika.application.calibration.cds_threshold_calibrator import run_calibration_if_due
from monika.application.calibration.confidence_calibrator import (
    apply_calibration_correction,
    calibrate_probability,
    compute_confidence_calibration,
    fit_isotonic_pav,
    fit_platt_scaling,
    get_calibrated_confidence,
)
from monika.application.calibration.prescreen_calibrator import (
    compute_prescreen_skip_quality,
    resolve_pending_prescreen_logs,
)
from monika.domain.ports.calibration_validation_store_port import (
    CdsTradeOutcomeRecord,
    ConfidenceOutcomeRecord,
    FreshnessChainTimestamps,
    MacroFreshnessTimestamps,
    ResolvedPrescreenSkipRecord,
)


class _MemoryCalStore:
    def __init__(self) -> None:
        self.cfg: dict[str, str] = {}
        self.cds_records: list[CdsTradeOutcomeRecord] = []
        self.conf_records: list[ConfidenceOutcomeRecord] = []
        self.skip_records: list[ResolvedPrescreenSkipRecord] = []
        self.pending_resolved_count: int = 3
        self.atr_pct_by_sym: dict[str, float] = {"EURUSD": 1.0, "XAUUSD": 2.0}
        self.commits: int = 0
        self.raise_on_cfg: bool = False

    async def get_system_config_value(self, key: str, *, tx: object) -> Optional[str]:
        if self.raise_on_cfg:
            raise RuntimeError("cfg read error")
        return self.cfg.get(key)

    async def upsert_system_config_value(self, key: str, value: str, *, tx: object, commit: bool = False) -> None:
        self.cfg[key] = value
        if commit:
            self.commits += 1

    async def bump_float_system_config(
        self,
        key: str,
        *,
        default_value: float,
        delta: float,
        max_value: float,
        tx: object,
    ) -> tuple[float, float]:
        cur = float(self.cfg.get(key, default_value))
        nxt = min(max_value, round(cur + delta, 4))
        self.cfg[key] = str(nxt)
        return cur, nxt

    async def commit_tx(self, tx: object) -> None:
        self.commits += 1

    async def list_cds_calibration_outcomes(
        self,
        *,
        since: datetime,
        as_of: datetime,
        exit_reasons: Sequence[str],
        tx: object,
    ) -> list[CdsTradeOutcomeRecord]:
        return list(self.cds_records)

    async def list_confidence_calibration_outcomes(
        self,
        *,
        exit_reasons: Sequence[str],
        tx: object,
    ) -> list[ConfidenceOutcomeRecord]:
        return list(self.conf_records)

    async def resolve_pending_prescreen_logs(
        self,
        *,
        cutoff: datetime,
        limit: int = 200,
        tx: object,
    ) -> int:
        return self.pending_resolved_count

    async def list_resolved_prescreen_skips(
        self,
        *,
        limit: int = 300,
        tx: object,
    ) -> list[ResolvedPrescreenSkipRecord]:
        return list(self.skip_records)

    async def get_symbol_atr_pct(self, symbol: str, *, tx: object) -> float:
        return self.atr_pct_by_sym.get(symbol, 0.5)

    async def get_temporal_freshness_chain_timestamps(
        self,
        symbol: str,
        *,
        as_of: datetime,
        tx: object,
    ) -> FreshnessChainTimestamps:
        return FreshnessChainTimestamps()

    async def get_macro_freshness_timestamps(
        self,
        *,
        as_of: datetime,
        eod_cutoff: datetime,
        tx: object,
    ) -> MacroFreshnessTimestamps:
        return MacroFreshnessTimestamps()

    async def get_latest_ohlcv_timestamp(
        self,
        symbol: str,
        timeframe: str,
        *,
        as_of: datetime,
        use_canonical: bool = True,
        tx: object,
    ) -> Optional[datetime]:
        return None

    async def get_latest_indicator_timestamp(
        self,
        symbol: str,
        timeframe: str,
        *,
        as_of: datetime,
        tx: object,
    ) -> Optional[datetime]:
        return None


@pytest.mark.asyncio
async def test_cds_threshold_calibrator_full_coverage() -> None:
    store = _MemoryCalStore()
    now = datetime(2026, 6, 15, 12, 0, tzinfo=UTC)

    # Corrupt JSON in CALIBRATION_KEY -> falls through exception to compute calibration
    store.cfg["cds_threshold_calibration"] = "{bad json"
    res_insuff = await run_calibration_if_due(None, {}, as_of=now, store=store)
    assert res_insuff["status"] == "insufficient_data"

    # Skipped if last_run < 24h ago
    store.cfg["cds_threshold_calibration"] = json.dumps({"last_run": (now - timedelta(hours=2)).isoformat()})
    res_skip = await run_calibration_if_due(None, {}, as_of=now, store=store)
    assert res_skip["status"] == "skipped"

    # Due + non-predictive with N >= 25 (triggers manual review recommendation, no threshold change)
    store.cfg["cds_threshold_calibration"] = json.dumps({"last_run": (now - timedelta(hours=30)).isoformat()})
    store.cds_records = [
        CdsTradeOutcomeRecord(cds_score=0.35, pnl_pct=1.0, exit_reason="tp_hit") for _ in range(25)
    ] + [CdsTradeOutcomeRecord(cds_score=1.5, pnl_pct=-1.0, exit_reason="sl_hit")]
    res_non_pred = await run_calibration_if_due(None, {}, as_of=now, store=store)
    assert res_non_pred["is_cds_predictive"] is False and res_non_pred["recommendations"]

    # Predictive with high_wr < 25 AND warning_wr ~ low_wr -> lowers block_buysell and raises warning + persists dynamic_cds_thresholds
    low_wins = [CdsTradeOutcomeRecord(cds_score=0.10, pnl_pct=1.0, exit_reason="tp_hit") for _ in range(15)]
    warn_wins = [CdsTradeOutcomeRecord(cds_score=0.25, pnl_pct=1.0, exit_reason="tp_hit") for _ in range(5)]
    med_rec = [CdsTradeOutcomeRecord(cds_score=0.35, pnl_pct=-1.0, exit_reason="sl_hit")]
    high_losses = [CdsTradeOutcomeRecord(cds_score=0.70, pnl_pct=-1.0, exit_reason="sl_hit") for _ in range(10)]
    store.cfg["cds_threshold_calibration"] = json.dumps({"last_run": (now - timedelta(hours=30)).isoformat()})
    store.cds_records = low_wins + warn_wins + med_rec + high_losses
    res_pred = await run_calibration_if_due(None, {}, as_of=now, store=store)
    assert res_pred["new_thresholds"]["block_buysell"] == 0.40 and res_pred["new_thresholds"]["warning"] == 0.25
    assert "dynamic_cds_thresholds" in store.cfg

    # Predictive WITHOUT adjustments (high_wr >= 25 and warning_wr differs from low_wr by >= 5)
    low_mix = [CdsTradeOutcomeRecord(cds_score=0.10, pnl_pct=1.0, exit_reason="tp_hit") for _ in range(12)] + [
        CdsTradeOutcomeRecord(cds_score=0.10, pnl_pct=-1.0, exit_reason="sl_hit") for _ in range(3)
    ]
    warn_diff = [CdsTradeOutcomeRecord(cds_score=0.25, pnl_pct=-1.0, exit_reason="sl_hit") for _ in range(5)]
    high_ok = [CdsTradeOutcomeRecord(cds_score=0.80, pnl_pct=1.0, exit_reason="tp_hit") for _ in range(4)] + [
        CdsTradeOutcomeRecord(cds_score=0.80, pnl_pct=-1.0, exit_reason="sl_hit") for _ in range(6)
    ]
    store.cfg.pop("cds_threshold_calibration", None)
    store.cds_records = low_mix + warn_diff + high_ok
    res_opt = await run_calibration_if_due(None, {}, as_of=now, store=store)
    assert res_opt["is_cds_predictive"] is True and res_opt["recommendations"] == []


@pytest.mark.asyncio
async def test_confidence_calibrator_and_prescreen_full_coverage(monkeypatch: pytest.MonkeyPatch) -> None:
    store = _MemoryCalStore()
    monkeypatch.setattr(
        "monika.application.bootstrap.resolve_port",
        lambda name, iface, override=None: override if override is not None else store,
    )

    # fit_platt_scaling edge cases: n < 5, zero variance, max_iter=100 convergence & det < 1e-15 early break
    assert fit_platt_scaling([0.6, 0.7], [1, 0]) == (1.0, 0.0)
    assert fit_platt_scaling([0.7] * 6, [1, 1, 0, 0, 1, 0])[0] == 0.0
    a_sep, b_sep = fit_platt_scaling([0.2, 0.25, 0.8, 0.85, 0.9], [0, 0, 1, 1, 1], max_iter=50)
    assert isinstance(a_sep, float) and isinstance(b_sep, float)
    # Trigger det < 1e-15 early break when all points saturate after clamping
    fit_platt_scaling([50.0, 50.0, 50.0, 50.0, 50.01], [0, 0, 0, 0, 1], max_iter=30)
    # Trigger loop completing max_iter without early break (L47->86)
    fit_platt_scaling([0.1, 0.3, 0.5, 0.7, 0.9], [0, 1, 0, 1, 0], max_iter=1)

    # fit_isotonic_pav empty + non-monotonic pooling stepping back (i > 0)
    assert fit_isotonic_pav([], []) == []
    bins = fit_isotonic_pav([0.1, 0.2, 0.3, 0.4], [1, 0, 1, 0])
    assert bins and all("calibrated_prob" in b for b in bins)

    # calibrate_probability: platt, pav in-bin, below min_x, above max_x, raw fallback (gap between bins)
    assert 0.0 <= calibrate_probability(0.8, platt_params=(1.0, 0.0)) <= 1.0
    gap_bins = [
        {"min_x": 0.3, "max_x": 0.4, "calibrated_prob": 0.35},
        {"min_x": 0.7, "max_x": 0.8, "calibrated_prob": 0.75},
    ]
    assert calibrate_probability(0.35, pav_bins=gap_bins) == 0.35
    assert calibrate_probability(0.10, pav_bins=gap_bins) == 0.35
    assert calibrate_probability(0.95, pav_bins=gap_bins) == 0.75
    assert calibrate_probability(0.55, pav_bins=gap_bins) == 0.55
    assert calibrate_probability(0.55) == 0.55

    # compute_confidence_calibration: insufficient (<20), single populated band (<2 bands_with_data -> insufficient_data), monotonic (calibrated), uncalibrated REVIEW_ONLY & RAISE_THRESHOLD
    store.conf_records = [ConfidenceOutcomeRecord(0.85, "tp_hit", "trending") for _ in range(10)]
    assert (await compute_confidence_calibration(None, store=store))["status"] == "insufficient_data"

    store.conf_records = [ConfidenceOutcomeRecord(0.85, "tp_hit", "trending") for _ in range(22)]
    assert (await compute_confidence_calibration(None, store=store))["status"] == "insufficient_data"

    # Calibrated monotonic + trending/ranging >= 25 each (triggers L226-231)
    cal_recs: list[ConfidenceOutcomeRecord] = []
    cal_recs += [ConfidenceOutcomeRecord(0.62, "sl_hit", "trend_up") for _ in range(15)]
    cal_recs += [ConfidenceOutcomeRecord(0.67, "sl_hit", "trend_up") for _ in range(5)] + [
        ConfidenceOutcomeRecord(0.67, "tp_hit", "trend_up") for _ in range(5)
    ]
    cal_recs += [ConfidenceOutcomeRecord(0.72, "sl_hit", "ranging_chop") for _ in range(3)] + [
        ConfidenceOutcomeRecord(0.72, "tp_hit", "ranging_chop") for _ in range(12)
    ]
    cal_recs += [ConfidenceOutcomeRecord(0.77, "tp_hit", "ranging_chop") for _ in range(10)]
    cal_recs += [ConfidenceOutcomeRecord(0.88, "tp_hit", "ranging_chop") for _ in range(10)]
    store.conf_records = cal_recs
    res_cal = await compute_confidence_calibration(None, store=store)
    assert (
        res_cal["status"] == "calibrated"
        and "trending" in res_cal["regime_models"]
        and "ranging" in res_cal["regime_models"]
    )

    # REVIEW_ONLY (non-monotonic middle dip, highest >= lowest)
    rev_recs = (
        [ConfidenceOutcomeRecord(0.62, "sl_hit", "neutral") for _ in range(5)]
        + [ConfidenceOutcomeRecord(0.72, "tp_hit", "neutral") for _ in range(5)]
        + [ConfidenceOutcomeRecord(0.77, "sl_hit", "neutral") for _ in range(5)]
        + [ConfidenceOutcomeRecord(0.85, "tp_hit", "neutral") for _ in range(5)]
    )
    store.conf_records = rev_recs
    assert (await compute_confidence_calibration(None, store=store))["recommendation"] == "REVIEW_ONLY"

    # Uncalibrated RAISE_THRESHOLD (>= 60 records) + apply_calibration_correction (insufficient <60 & active >=60)
    store.conf_records = [ConfidenceOutcomeRecord(0.62, "sl_hit", "neutral") for _ in range(10)]
    await apply_calibration_correction(object(), {}, store=store)  # <60 early return

    raise_recs = [ConfidenceOutcomeRecord(0.62, "tp_hit", "trend") for _ in range(30)] + [
        ConfidenceOutcomeRecord(0.88, "sl_hit", "range") for _ in range(35)
    ]
    store.conf_records = raise_recs
    await apply_calibration_correction(object(), {"trading": {"auto_execute_min_confidence": 0.6}}, store=store)
    assert "calibration_model_params" in store.cfg and "auto_execute_min_confidence_override" in store.cfg

    # apply_calibration_correction >= 60 records WITHOUT uncalibrated RAISE_THRESHOLD branch (L367->exit)
    store.conf_records = cal_recs
    await apply_calibration_correction(object(), {}, store=store)

    # get_calibrated_confidence: no session, missing cfg (None), regime-specific hit, general platt hit, no-platt hit, exception fallback
    assert await get_calibrated_confidence(None, 0.80) == 0.65
    assert await get_calibrated_confidence(None, 0.40) == 0.35

    store.cfg.pop("calibration_model_params", None)
    assert await get_calibrated_confidence(object(), 0.80, store=store) == 0.70

    store.cfg["calibration_model_params"] = json.dumps(
        {
            "regime_models": {"trending": {"platt_scaling": {"a": 1.0, "b": 0.0}}},
            "platt_scaling": {"a": 0.5, "b": 0.1},
        }
    )
    assert 0.0 <= await get_calibrated_confidence(object(), 0.7, regime="strong_trend", store=store) <= 1.0
    assert 0.0 <= await get_calibrated_confidence(object(), 0.7, regime="ranging", store=store) <= 1.0
    store.cfg["calibration_model_params"] = json.dumps({})
    assert await get_calibrated_confidence(object(), 0.80, store=store) == 0.70

    store.raise_on_cfg = True
    assert await get_calibrated_confidence(object(), 0.55, store=store) == 0.55
    assert await get_calibrated_confidence(object(), 0.30, store=store) == 0.25

    # PrescreenCalibrator
    assert await resolve_pending_prescreen_logs(None, store=store) == 3
    store.skip_records = [ResolvedPrescreenSkipRecord("EURUSD", "r", 1.1, 1.1)]
    assert (await compute_prescreen_skip_quality(None, store=store))["status"] == "insufficient_data"

    skips: list[ResolvedPrescreenSkipRecord] = []
    # local_heuristic >= 10 with high false-skip rate (>35%), plus price_at_check <= 0 skip, while llm_prescreen < 10
    skips.append(ResolvedPrescreenSkipRecord("EURUSD", "Quick local check: skip", None, 1.10))
    for i in range(10):
        skips.append(ResolvedPrescreenSkipRecord("EURUSD", "Quick local check: skip", 1.00, 1.05 if i < 5 else 1.001))
    for i in range(9):
        skips.append(ResolvedPrescreenSkipRecord("XAUUSD", "llm rejected", 2000.0, 2001.0))
    store.skip_records = skips
    res_pq = await compute_prescreen_skip_quality(None, store=store)
    assert res_pq["status"] == "analyzed" and res_pq["llm_prescreen"]["insufficient_data"] is True
    assert "high" in res_pq["local_heuristic"]["recommendation"]

    # Both acceptable (false_skip_rate <= 35%) + cache hit on atr_cache
    store.skip_records = [
        ResolvedPrescreenSkipRecord("EURUSD", "Quick local check: skip", 1.00, 1.001) for _ in range(10)
    ] + [ResolvedPrescreenSkipRecord("XAUUSD", "llm rejected", 2000.0, 2001.0) for _ in range(10)]
    res_pq2 = await compute_prescreen_skip_quality(None, store=store)
    assert "acceptable" in res_pq2["local_heuristic"]["recommendation"] and res_pq2["false_skip_rate"] == 0.0
    # Verify without explicit store override (exercises _resolve_store in all 3 modules)
    assert await resolve_pending_prescreen_logs(None) == 3
