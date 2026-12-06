# ==============================================================================
# File: application/analysis/debate/analyst_brier_ledger.py
# ==============================================================================

"""Rolling empirical Brier ledger & same-model groupthink detector for Debate analysts."""

from __future__ import annotations

from datetime import UTC, datetime, timedelta
import json
import logging
from typing import Any, Mapping, Optional

from monika.core.analytics.trade_metrics import is_trade_win
from monika.core.container import get_container
from monika.core.primitives.constants import MARKET_OUTCOME_EXIT_REASONS
from monika.domain.ports.analytics_store_port import AnalyticsQueryStorePort, ClosedTradeWithAnalysis

logger = logging.getLogger("TradingAgent.Debate.BrierLedger")

_BASELINE_BRIER = 0.25


def _resolve_analytics_store(store: Optional[AnalyticsQueryStorePort] = None) -> Optional[AnalyticsQueryStorePort]:
    if store is not None:
        return store
    container = get_container()
    if hasattr(container, "get_port"):
        resolved = container.get_port("analytics_query_store", None)
        if resolved is not None:
            return resolved
    return None


def _shrink_brier(sum_sq_err: float, count: int, prior_k: int) -> float:
    eff_k = max(1, int(prior_k))
    return round((sum_sq_err + float(eff_k) * _BASELINE_BRIER) / float(count + eff_k), 4)


def _clamp_prob(raw_conf: Optional[float]) -> float:
    if raw_conf is None:
        return 0.65
    val = float(raw_conf)
    if val != val:
        return 0.65
    if val > 1.0:
        val = val / 100.0
    return max(0.50, min(0.99, val))


def detect_same_model_groupthink(settings: Optional[Mapping[str, Any]]) -> bool:
    """Return True if bull, bear, and judge roles resolve to an identical primary model."""
    if not isinstance(settings, Mapping):
        return False
    llm_cfg = settings.get("llm")
    if not isinstance(llm_cfg, Mapping):
        return False
    roles = llm_cfg.get("task_roles")
    if not isinstance(roles, Mapping):
        return False
    models: list[str] = []
    for role_name in ("debate_bull", "debate_bear", "debate_judge"):
        entry = roles.get(role_name)
        prim = str(entry.get("primary") or "").strip().lower() if isinstance(entry, Mapping) else ""
        if not prim:
            return False
        models.append(prim)
    return len(set(models)) == 1


def score_closed_trades_brier(
    rows: list[ClosedTradeWithAnalysis],
    *,
    prior_k: int = 15,
) -> dict[str, Any]:
    """Compute Laplace-shrunk Brier scores for bull/bear advocates and specialists from trade history."""
    bull_err = 0.0
    bull_n = 0
    bear_err = 0.0
    bear_n = 0
    spec_acc: dict[str, list[float | int]] = {
        "technical": [0.0, 0],
        "sentiment": [0.0, 0],
        "macro": [0.0, 0],
    }

    for row in rows:
        y = 1.0 if is_trade_win(row.trade) else 0.0
        dec = str(row.decision or row.trade.direction or "").strip().lower()
        p_prop = _clamp_prob(getattr(row, "confidence", None))

        if dec == "buy":
            bull_err += (p_prop - y) ** 2
            bull_n += 1
            bear_err += ((1.0 - p_prop) - y) ** 2
            bear_n += 1
        elif dec == "sell":
            bear_err += (p_prop - y) ** 2
            bear_n += 1
            bull_err += ((1.0 - p_prop) - y) ** 2
            bull_n += 1

        if row.specialist_biases_json:
            try:
                parsed = json.loads(row.specialist_biases_json)
                biases = parsed.get("biases", {}) if isinstance(parsed, dict) else {}
            except ValueError, TypeError:
                biases = {}
            for spec_name in ("technical", "sentiment", "macro"):
                bias = biases.get(spec_name)
                if bias not in ("bullish", "bearish") or dec not in ("buy", "sell"):
                    continue
                agreed = (bias == "bullish" and dec == "buy") or (bias == "bearish" and dec == "sell")
                p_spec = p_prop if agreed else (1.0 - p_prop)
                spec_acc[spec_name][0] = float(spec_acc[spec_name][0]) + (p_spec - y) ** 2
                spec_acc[spec_name][1] = int(spec_acc[spec_name][1]) + 1

    bull_brier = _shrink_brier(bull_err, bull_n, prior_k)
    bear_brier = _shrink_brier(bear_err, bear_n, prior_k)
    specialists = {k: _shrink_brier(float(v[0]), int(v[1]), prior_k) for k, v in spec_acc.items()}
    return {
        "bull_brier_score": bull_brier,
        "bear_brier_score": bear_brier,
        "bull_samples": bull_n,
        "bear_samples": bear_n,
        "specialist_brier_scores": specialists,
        "prior_k": prior_k,
    }


async def compute_analyst_brier_snapshot(
    session: Optional[object],
    *,
    settings: Optional[Mapping[str, Any]] = None,
    window: int = 50,
    prior_k: int = 15,
    store: Optional[AnalyticsQueryStorePort] = None,
) -> dict[str, Any]:
    """Fetch closed market-outcome trades and compute shrunken Brier scores + groupthink flag."""
    groupthink = detect_same_model_groupthink(settings)
    if groupthink:
        logger.warning(
            "[BrierLedger] debate_bull, debate_bear, and debate_judge share the same primary model (groupthink risk)."
        )

    eff_store = _resolve_analytics_store(store)
    rows: list[ClosedTradeWithAnalysis] = []
    if session is not None and eff_store is not None:
        try:
            since = datetime.now(UTC) - timedelta(days=90)
            rows = await eff_store.list_closed_trades_with_analysis(
                closed_since=since,
                exit_reasons=MARKET_OUTCOME_EXIT_REASONS,
                inner_join=True,
                order_desc=True,
                limit=max(1, int(window)),
                tx=session,
            )
        except Exception as exc:
            logger.debug("[BrierLedger] Closed-trade Brier query fallback to prior: %s", exc)
            rows = []

    res = score_closed_trades_brier(rows, prior_k=prior_k)
    res["same_model_groupthink_warning"] = groupthink
    return res


def inject_brier_context(
    original_context: Optional[dict[str, Any]],
    snapshot: Mapping[str, Any],
) -> dict[str, Any]:
    """Non-destructively inject rolling Brier ledger metrics into original_context."""
    ctx = dict(original_context) if isinstance(original_context, dict) else {}
    ctx.setdefault("bull_brier_score", snapshot.get("bull_brier_score", _BASELINE_BRIER))
    ctx.setdefault("bear_brier_score", snapshot.get("bear_brier_score", _BASELINE_BRIER))
    if "specialist_brier_scores" not in ctx and isinstance(snapshot.get("specialist_brier_scores"), dict):
        ctx["specialist_brier_scores"] = dict(snapshot["specialist_brier_scores"])
    ctx.setdefault("same_model_groupthink_warning", bool(snapshot.get("same_model_groupthink_warning", False)))
    return ctx


__all__ = [
    "compute_analyst_brier_snapshot",
    "detect_same_model_groupthink",
    "inject_brier_context",
    "score_closed_trades_brier",
]
