"""Central bank statement negation-safe Decision Model scorer helper."""

from __future__ import annotations

from collections.abc import Callable, Mapping, Sequence
import logging
from typing import Any, Dict, List

from monika.core.primitives.decision_primitives import (
    Choice,
    Noul,
    normalize_decisions_questions,
    parse_noul_bool,
    safe_finite_float,
)
from monika.domain.ports import runtime_ports
from monika.domain.ports.runtime_ports import resolve_native_decision_client

logger = logging.getLogger("TradingAgent.CentralBankDocScraper")


def is_cb_decision_scorer_enabled(settings: Mapping[str, Any] | None) -> bool:
    """Return whether Central Bank Decision Model tone scoring is enabled."""
    scraping_cfg = settings.get("scraping") if isinstance(settings, Mapping) else None
    if isinstance(scraping_cfg, Mapping):
        return bool(scraping_cfg.get("cb_decision_scorer_enabled", True))
    return True


def resolve_cb_decision_client(
    settings: Mapping[str, Any] | None,
    *,
    primary_client: Any = None,
    secondary_client: Any = None,
) -> tuple[Any, Any]:
    """Resolve primary (`gemini-decision-1`) and secondary (`opencode/jev-1.13-free`) CB clients."""
    pri = resolve_native_decision_client(
        settings=settings,
        primary_client=primary_client,
        gateway_role="decision_news_realtime",
        task_role="decision_news_realtime",
    )
    sec = secondary_client
    llm_cfg = settings.get("llm") if isinstance(settings, Mapping) else None
    if sec is None and isinstance(llm_cfg, Mapping):
        try:
            cand_sec = runtime_ports.create_llm_client(
                "opencode/jev-1.13-free", dict(settings or {}), {"task_role": "decision_news_realtime"}
            )
            if getattr(cand_sec, "supports_native_decisions", False) is True and callable(
                getattr(cand_sec, "classify_json", None)
            ):
                sec = cand_sec
        except Exception:
            sec = None
    return pri, sec


async def score_central_bank_paragraphs_with_decision_model(
    paragraphs: Sequence[str],
    *,
    settings: Mapping[str, Any] | None,
    analyze_tone_polarity_fn: Callable[[List[str]], tuple[float, List[str]]],
    bank: str = "FED",
    doc_type: str = "STATEMENT",
    primary_client: Any = None,
    secondary_client: Any = None,
) -> tuple[float, List[str], Dict[str, Any]]:
    """Score CB statement polarity with negation awareness via Decision Model + deterministic fallback."""
    para_list = [str(p) for p in paragraphs if str(p).strip()]
    det_score, det_phrases = analyze_tone_polarity_fn(para_list)
    if not para_list or not is_cb_decision_scorer_enabled(settings):
        return det_score, det_phrases, {"source": "deterministic_negation_safe", "score": det_score}

    pri, sec = resolve_cb_decision_client(
        settings,
        primary_client=primary_client,
        secondary_client=secondary_client,
    )
    questions = normalize_decisions_questions(
        {
            "policy_stance": Choice(
                instructions=(
                    "Evaluate net forward monetary policy stance of this central bank document, accounting strictly "
                    "for negation cues (e.g. 'no longer further firming', 'unlikely to hike', 'ruled out cuts'):"
                ),
                criteria={
                    "hawkish": "Signals tightening, higher-for-longer rates, persistent inflation alarm, or rejection of cuts",
                    "neutral": "Balanced data-dependent hold with symmetrical risks",
                    "dovish": "Signals easing, rate cuts, disinflation confidence, or end of tightening cycle",
                },
            ),
            "is_rate_hike_likely": Noul(
                instructions="Does the document signal that future policy rate hikes remain likely or actively considered?"
            ),
            "is_rate_cut_signaled": Noul(
                instructions="Does the document signal upcoming rate cuts, easing, or end of restrictive tightening?"
            ),
            "has_policy_reversal_or_negation": Noul(
                instructions="Does the text explicitly negate or walk back prior hawkish/dovish guidance?"
            ),
        },
        allow_indeterminate=True,
    )
    state = {
        "bank": bank,
        "doc_type": doc_type,
        "full_text": "\n\n".join(para_list)[:60000],
    }

    for src_name, client in (("gemini_decision_1", pri), ("opencode_jev_1_13_free", sec)):
        if client is None or not callable(getattr(client, "classify_json", None)):
            continue
        try:
            res = await client.classify_json(
                prompt="",
                state=state,
                decision_questions=questions,
                task_role="decision_news_realtime",
            )
            if not isinstance(res, dict) or not res:
                continue
            stance = str(res.get("policy_stance") or "").strip().lower()
            if stance == "indeterminate":
                continue
            probs = (res.get("_probabilities") or {}).get("policy_stance")
            if isinstance(probs, dict):
                p_hawk = safe_finite_float(probs.get("hawkish")) or 0.0
                p_dove = safe_finite_float(probs.get("dovish")) or 0.0
                score = round(max(-1.0, min(1.0, p_hawk - p_dove)), 3)
            else:
                score = 0.75 if stance == "hawkish" else (-0.75 if stance == "dovish" else 0.0)
            phrases = list(det_phrases)
            phrases.append(f"[Decision:{src_name}] stance={stance}")
            if parse_noul_bool(res.get("has_policy_reversal_or_negation"), default=False):
                phrases.append("[Decision] policy_negation_detected")
            return (
                score,
                phrases,
                {
                    "source": src_name,
                    "policy_stance": stance,
                    "score": score,
                },
            )
        except Exception as cb_err:
            logger.debug(f"[CentralBankDocScraper] Decision scorer '{src_name}' bypassed: {cb_err}")

    return det_score, det_phrases, {"source": "deterministic_negation_safe", "score": det_score}
