"""Helpers for debate_judge_node: limits, fallback, per-call ToolExecutor, lie-detector."""

from __future__ import annotations
import asyncio
import inspect
import logging
from collections.abc import Callable, Mapping
from typing import AsyncContextManager
from monika.application.analysis.debate.analyst_brier_ledger import compute_analyst_brier_snapshot
from monika.application.analysis.tools.tool_executor import ToolExecutor
from monika.application.graph.nodes.debate.helpers import resolve_debate_timeout
from monika.core.primitives.decision_primitives import Noul, extract_binary_prob, normalize_decisions_questions

logger = logging.getLogger("TradingAgent.Graph.Debate.JudgeHelpers")
JUDGE_MIN_MAX_TOKENS, JUDGE_MAX_TIMEOUT_SECONDS = 16384, 60.0
JUDGE_FALLBACK_MODEL, LIE_DETECTOR_MODEL = "gemini-3.1-flash-lite", "gemini-decision-2"
_TRANSIENT = ("503", "service unavailable", "overloaded", "empty", "rate limit")


def _lie_res(ok: bool, p: float | None = None, err: str = "") -> dict[str, object]:
    out: dict[str, object] = {"checked": ok, "model": LIE_DETECTOR_MODEL, "deception_prob": p}
    out["flagged"] = p is not None and p >= 0.70
    if err:
        out["error"] = err
    return out


def enforce_judge_client_limits(client: object, settings: Mapping[str, object]) -> tuple[int, float]:
    """Ensure Judge max_tokens >= 16384 and per-turn timeout <= 60s."""
    raw = getattr(client, "max_tokens", None)
    eff = max(JUDGE_MIN_MAX_TOKENS, raw) if isinstance(raw, int) and not isinstance(raw, bool) else JUDGE_MIN_MAX_TOKENS
    if client is not None and hasattr(client, "max_tokens"):
        setattr(client, "max_tokens", eff)
    return eff, min(max(1.0, float(resolve_debate_timeout(dict(settings), client))), JUDGE_MAX_TIMEOUT_SECONDS)


def is_transient_or_empty_verdict(verdict: object = None, err: BaseException | None = None) -> bool:
    """Return True on 503/overload/timeout errors or missing/empty judge verdicts."""
    if err is not None:
        return isinstance(err, TimeoutError) or any(t in str(err).lower() for t in _TRANSIENT)
    return (
        not isinstance(verdict, Mapping)
        or not str(verdict.get("final_decision") or verdict.get("decision") or "").strip()
    )


def resolve_judge_fallback_client(settings: Mapping[str, object], get_client_fn: Callable[..., object]) -> object:
    """Resolve gemini-3.1-flash-lite (High) fallback client for judge 503/empty recovery."""
    cfg = dict(settings)
    cli = get_client_fn("debate_judge_fallback", cfg) or get_client_fn("debate_judge", cfg)
    if cli is not None:
        for k, v in (("model", JUDGE_FALLBACK_MODEL), ("thinking_level", "high"), ("max_tokens", JUDGE_MIN_MAX_TOKENS)):
            if hasattr(cli, k):
                setattr(cli, k, v)
    return cli


class PerCallToolExecutor:
    """Opens and closes a fresh short DB tx for each tool call (zero tx held over LLM)."""

    def __init__(self, open_tx: Callable[[], AsyncContextManager[object]], settings: Mapping[str, object], symbol: str):
        self._open_tx, self._settings, self._symbol = open_tx, dict(settings), symbol

    async def execute(self, tool_name: str, tool_input: dict[str, object]) -> object:
        async with self._open_tx() as session:
            return await ToolExecutor(session=session, settings=self._settings, symbol=self._symbol).execute(
                tool_name, tool_input
            )


async def load_brier_snapshot_short_tx(
    open_tx: Callable[[], AsyncContextManager[object]], settings: Mapping[str, object]
) -> dict[str, object]:
    """Load rolling analyst Brier snapshot in a short DB tx closed before LLM calls."""
    try:
        async with open_tx() as session:
            return await compute_analyst_brier_snapshot(session, settings=settings)
    except Exception as exc:
        logger.debug("Brier snapshot short tx unavailable (non-fatal): %s", exc)
        return {}


async def run_lie_detector_check(
    sym: str,
    verdict: Mapping[str, object],
    fact_sheet: Mapping[str, object],
    settings: Mapping[str, object],
    resolve_fn: Callable[..., object],
) -> dict[str, object]:
    """Verify Judge verdict grounding via gemini-decision-2 lie-detector Noul probe."""
    cli = resolve_fn(settings=dict(settings), gateway_role="debate_judge", task_role="debate_judge")
    classify_fn = getattr(cli, "classify_json", None) if cli is not None else None
    if not callable(classify_fn):
        return _lie_res(False)
    q = normalize_decisions_questions(
        {
            "contains_fabricated_or_inverted_claim": Noul(
                instructions=f"Fabricated or inverted facts in {sym} verdict vs fact_sheet?",
                criteria={"true": "Fabricated or inverted claim.", "false": "Aligned with fact_sheet."},
            )
        },
        allow_indeterminate=True,
    )
    state = {"symbol": sym, "verdict": dict(verdict), "fact_sheet": dict(fact_sheet)}
    try:
        async with asyncio.timeout(10.0):
            raw_call = classify_fn(prompt="", state=state, decision_questions=q, task_role="debate_judge")
            res = await raw_call if inspect.isawaitable(raw_call) else raw_call
        return _lie_res(
            True,
            p=extract_binary_prob(res, "contains_fabricated_or_inverted_claim") if isinstance(res, Mapping) else None,
        )
    except Exception as exc:
        logger.warning("[%s] Judge lie-detector probe failed (non-fatal): %s", sym, exc)
        return _lie_res(False, err=str(exc))
