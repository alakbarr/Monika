"""Arbitration result model and empirical Brier/recency weighting helpers."""

from __future__ import annotations

import logging
import math
from dataclasses import dataclass, field
from datetime import datetime, timedelta, timezone
from typing import Any, Dict, List, Optional

import monika.core.primitives.clock as clock
from monika.core.risk.quant_scorecard import is_ai_discretionary_source
from monika.domain.ports.analysis_repository import get_analysis_data_port
from monika.domain.ports.memory_store_port import get_memory_store_port

logger = logging.getLogger("TradingAgent.SignalArbitrator")


@dataclass
class ArbitrationResult:
    symbol: str
    decision: str  # buy | sell | avoid | wait
    confidence: float
    risk_multiplier: float
    selected_source: str  # quant | llm | concordant | defensive_override | conflict_suppression
    arbitration_reason: str
    entry_price: Optional[float] = None
    stop_loss: Optional[float] = None
    take_profit: Optional[float] = None
    meta: Dict[str, Any] = field(default_factory=dict)

    @property
    def final_direction(self) -> str:
        return self.decision

    @property
    def final_confidence(self) -> float:
        return self.confidence

    @property
    def reasoning(self) -> str:
        return self.arbitration_reason

    @property
    def conflict_detected(self) -> bool:
        return bool(self.meta.get("conflict_detected", False))


async def compute_empirical_arbitrator_weights(
    session,
    default_quant: float = 0.45,
    default_llm: float = 0.55,
    lookback_limit: int = 30,
    decay_factor: float = 0.94,
    symbol: Optional[str] = None,
    as_of: Optional[datetime] = None,
) -> tuple[float, float]:
    """
    Menghitung bobot empiris dinamis untuk Quant vs LLM berbasis inverse Brier Score (1 - Brier)
    dari trade historis tertutup dengan pembobotan peluruhan waktu (recency decay) dan streak penalty.
    Clamps bobot pada rentang aman [0.20, 0.80].
    Fallback ke (default_quant, default_llm) jika sampel < 10.
    """
    if not session:
        return default_quant, default_llm
    try:
        from types import SimpleNamespace

        from monika.domain.ports.analysis_repository import get_analysis_data_port

        port = get_analysis_data_port(session)
        raw_pairs = (
            await port.get_closed_trades_with_analyses(limit=lookback_limit, as_of=as_of) if port is not None else []
        )
        records = [
            (
                SimpleNamespace(**p["trade"]),
                SimpleNamespace(**p["analysis"]) if p.get("analysis") is not None else None,
            )
            for p in raw_pairs
        ]
        if len(records) < 10:
            return default_quant, default_llm

        brier_llm_list = []
        brier_quant_list = []
        recent_llm_outcomes = []
        recent_quant_outcomes = []

        clean_sym = symbol.strip().upper() if symbol else None

        for idx, item in enumerate(records):
            rec = item[0] if isinstance(item, (tuple, list)) else item
            ana = item[1] if isinstance(item, (tuple, list)) and len(item) > 1 else None

            is_win = (
                1.0
                if (
                    getattr(rec, "exit_reason", None) == "tp_hit" or (getattr(rec, "pnl_pct", None) and rec.pnl_pct > 0)
                )
                else 0.0
            )

            # Exponential recency decay (idx 0 is most recent)
            rec_w = float(decay_factor**idx)
            # Extra weight if symbol matches
            rec_sym = (getattr(rec, "symbol", "") or "").strip().upper()
            if clean_sym and rec_sym == clean_sym:
                rec_w *= 1.4

            # LLM Brier extraction
            if ana and getattr(ana, "confidence", None) is not None:
                try:
                    conf_l = float(ana.confidence)
                    if not (math.isnan(conf_l) or math.isinf(conf_l)):
                        err_sq = (conf_l - is_win) ** 2
                        brier_llm_list.append((err_sq, rec_w))
                        if len(recent_llm_outcomes) < 5:
                            recent_llm_outcomes.append(is_win)
                except ValueError, TypeError:
                    logging.getLogger("monika.suppressed").debug("suppressed")

            # Quant Brier extraction: only evaluate when explicit quant source is available
            rec_src = getattr(rec, "decision_source", "") or ""
            ana_strat = getattr(ana, "source_strategy_id", None) if ana else None
            has_quant_src = not is_ai_discretionary_source(ana_strat, rec_src) and (
                rec_src in ("quant", "strategy_runner", "concordant") or ana_strat is not None
            )
            if has_quant_src:
                q_conf = None
                if ana and getattr(ana, "strategy_confidence", None) is not None:
                    try:
                        c_val = getattr(ana, "strategy_confidence")
                        if c_val is not None:
                            f_c = float(c_val)
                            if not (math.isnan(f_c) or math.isinf(f_c)):
                                q_conf = f_c
                    except ValueError, TypeError:
                        q_conf = None
                elif getattr(rec, "confidence", None) is not None and rec_src in ("quant", "strategy_runner"):
                    try:
                        f_c = float(getattr(rec, "confidence"))
                        if not (math.isnan(f_c) or math.isinf(f_c)):
                            q_conf = f_c
                    except ValueError, TypeError:
                        q_conf = None

                if q_conf is not None:
                    err_sq = (q_conf - is_win) ** 2
                    brier_quant_list.append((err_sq, rec_w))
                    if len(recent_quant_outcomes) < 5:
                        recent_quant_outcomes.append(is_win)

        # Weighted mean Brier calculations
        if len(brier_llm_list) >= 8:
            sum_weighted_err = sum(err * w for err, w in brier_llm_list)
            sum_weights = sum(w for _, w in brier_llm_list)
            mean_brier_llm = sum_weighted_err / max(1e-6, sum_weights)
        else:
            mean_brier_llm = 0.25

        if len(brier_quant_list) >= 8:
            sum_weighted_err = sum(err * w for err, w in brier_quant_list)
            sum_weights = sum(w for _, w in brier_quant_list)
            mean_brier_quant = sum_weighted_err / max(1e-6, sum_weights)
        else:
            mean_brier_quant = 0.25

        # Streak adjustments: penalty for 3 consecutive losses
        llm_streak_mult = 1.0
        if len(recent_llm_outcomes) >= 3 and all(w == 0.0 for w in recent_llm_outcomes[:3]):
            llm_streak_mult = 0.88  # 12% penalty on losing streak
        elif len(recent_llm_outcomes) >= 3 and all(w == 1.0 for w in recent_llm_outcomes[:3]):
            llm_streak_mult = 1.08  # 8% reward on winning streak

        quant_streak_mult = 1.0
        if len(recent_quant_outcomes) >= 3 and all(w == 0.0 for w in recent_quant_outcomes[:3]):
            quant_streak_mult = 0.88
        elif len(recent_quant_outcomes) >= 3 and all(w == 1.0 for w in recent_quant_outcomes[:3]):
            quant_streak_mult = 1.08

        acc_q = max(0.01, (1.0 - mean_brier_quant) * quant_streak_mult)
        acc_l = max(0.01, (1.0 - mean_brier_llm) * llm_streak_mult)

        total_acc = acc_q + acc_l
        raw_w_q = acc_q / max(1e-6, total_acc)

        clamped_w_q = max(0.20, min(0.80, raw_w_q))
        clamped_w_l = round(1.0 - clamped_w_q, 4)
        return round(clamped_w_q, 4), clamped_w_l
    except Exception as e:
        logger.debug(f"Dynamic arbitrator weight computation fallback: {e}")
        return default_quant, default_llm
