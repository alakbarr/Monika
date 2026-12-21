"""Tier-1 Batched Decision Model Triage promoting top uncorrelated A+ setups to Tier-2 LLM."""

from __future__ import annotations

import asyncio
from collections.abc import Mapping, Sequence
import logging
from typing import Any

from typesafe_sdk import Choice, Score

from monika.core.primitives._decision_batch import _resolve_raw_decision_client
from monika.core.primitives.decision_primitives import is_score_uncertain

logger = logging.getLogger("TradingAgent.OpportunityTriage")

_TRIAGE_RUBRIC = (
    "Select high-conviction, uncorrelated institutional trading candidates from pre-screened Tier-0 setups. "
    "PROMOTE_TIER2 only when HTF exhaustion aligns with tight spread (<8% ATR), clean DXY alignment, and cluster diversity. "
    "SKIP_NOISE for weaker redundant setups."
)


def _chunk_size_for_client(raw_client: Any) -> int:
    model_str = str(getattr(raw_client, "resolved_model", None) or getattr(raw_client, "model", None) or "").lower()
    prov_str = str(getattr(raw_client, "provider_name", None) or "").lower()
    if any(tok in model_str for tok in ("jev", "opencode", "typesafe")) or prov_str in ("typesafe", "opencode"):
        return 3
    return 12


def _compact_card(pos: int, card: Mapping[str, Any]) -> dict[str, Any]:
    return {
        "id": pos,
        "symbol": card.get("symbol"),
        "cluster": card.get("cluster"),
        "setup": card.get("setup"),
        "direction": card.get("direction"),
        "edge_score": card.get("edge_score"),
        "h4_z20": card.get("h4_z20"),
        "h4_rsi2": card.get("h4_rsi2"),
        "h1_z20": card.get("h1_z20"),
        "h1_rsi2": card.get("h1_rsi2"),
        "spread_atr_pct": card.get("spread_atr_pct"),
        "dxy_polarity": card.get("dxy_polarity"),
    }


def _extract_choice_value(answer: Any) -> str:
    val = getattr(answer, "choice", None)
    if val is None:
        val = getattr(answer, "value", answer)
    if isinstance(val, Mapping):
        val = val.get("choice", val.get("value", "SKIP_NOISE"))
    return str(val or "SKIP_NOISE").strip().upper()


def _extract_score_value(answer: Any, default: float) -> float:
    val = getattr(answer, "score", None)
    if val is None:
        val = getattr(answer, "value", answer)
    if isinstance(val, Mapping):
        val = val.get("score", val.get("value", default))
    if isinstance(val, bool):
        return default
    try:
        out = float(val)
    except TypeError, ValueError:
        return default
    if 0.0 <= out <= 4.0:
        return out * 25.0
    return max(0.0, min(100.0, out))


def _extract_answer_confidence(answer: Any) -> float:
    raw = getattr(answer, "confidence", None)
    if raw is None and isinstance(answer, Mapping):
        raw = answer.get("confidence")
    if isinstance(raw, bool) or raw is None:
        return 0.0
    try:
        return max(0.0, min(1.0, float(raw)))
    except TypeError, ValueError:
        return 0.0


def _build_triage_item_questions(idx: int, card: Mapping[str, Any]) -> dict[str, Any]:
    sym_lbl = str(card.get("symbol") or idx)
    setup_lbl = str(card.get("setup") or "SETUP")
    return {
        f"c{idx}_action": Choice(
            instructions=f"Decision for #{idx} {sym_lbl} ({setup_lbl} {card.get('direction')})",
            criteria={
                "PROMOTE_TIER2": "High-conviction uncorrelated setup with tight spread and macro/DXY alignment",
                "SKIP_NOISE": "Weak, noisy, or redundant setup better left for next cycle",
            },
        ),
        f"c{idx}_priority": Score(
            instructions=f"Conviction priority tier (0=reject, 4=highest institutional A+) for #{idx} {sym_lbl}",
            criteria=[
                "0: Noise — skip or redundant exposure",
                "1: Marginal edge",
                "2: Solid secondary setup",
                "3: High-conviction clean setup",
                "4: Institutional A+ uncorrelated extreme",
            ],
        ),
    }


async def triage_scanner_candidates(
    candidates: Sequence[Mapping[str, Any]],
    *,
    client: Any = None,
    macro_regime: str = "NEUTRAL",
    dxy_polarity: str = "UNKNOWN",
    min_candidates: int = 1,
    max_candidates: int = 8,
    timeout_seconds: float = 20.0,
) -> dict[str, Any]:
    """Promote top uncorrelated Tier-0 candidates to Tier-2 LLM via batched Decision Model."""
    if not candidates:
        return {
            "triage_mode": "empty",
            "promoted": [],
            "dropped": [],
            "errors": [],
        }

    eff_max = max(1, int(max_candidates))
    eff_min = max(1, min(eff_max, int(min_candidates)))
    ordered = sorted((dict(c) for c in candidates), key=lambda c: float(c.get("edge_score") or 0.0), reverse=True)

    use_classify_json = client is not None and callable(getattr(client, "classify_json", None))
    raw_client = None if use_classify_json else (_resolve_raw_decision_client(client) if client is not None else None)
    if not use_classify_json and raw_client is None:
        return {
            "triage_mode": "deterministic_fallback",
            "promoted": ordered[:eff_max],
            "dropped": ordered[eff_max:],
            "errors": [],
        }

    promoted_scored: list[tuple[float, dict[str, Any]]] = []
    dropped: list[dict[str, Any]] = []
    high_conf_veto_syms: set[str] = set()
    errors: list[str] = []

    if use_classify_json:
        from monika.core.primitives._decision_batch import run_batched_decision_items

        batch_res = await run_batched_decision_items(
            items=ordered,
            client=client,
            build_item_questions=lambda idx, card: _build_triage_item_questions(idx, card),
            build_batch_state=lambda chunk_cards: {
                "rubric": _TRIAGE_RUBRIC,
                "macro_regime": macro_regime,
                "dxy_polarity": dxy_polarity,
                "batch_size": len(chunk_cards),
                "candidates": [_compact_card(i, c) for i, c in enumerate(chunk_cards, start=1)],
            },
            task_role="stage2_prescreen",
            chunk_size=12,
            timeout_seconds=timeout_seconds,
        )
        errors.extend(batch_res.errors)
        chunk_sz = _chunk_size_for_client(client)
        for pos, (card, sliced) in enumerate(zip(ordered, batch_res.items)):
            if not sliced:
                continue
            local_idx = (pos % chunk_sz) + 1
            act_k = f"c{local_idx}_action"
            prio_k = f"c{local_idx}_priority"
            action = _extract_choice_value(sliced.get(act_k))
            default_prio = float(card.get("edge_score") or 50.0)
            prio_uncertain = is_score_uncertain(sliced, prio_k, min_spread_confidence=0.55, missing_is_uncertain=False)
            prio = default_prio if prio_uncertain else _extract_score_value(sliced.get(prio_k), default_prio)
            conf_map = sliced.get("_confidences")
            act_conf = (
                float(conf_map.get(act_k, 0.0))
                if isinstance(conf_map, Mapping) and isinstance(conf_map.get(act_k), (int, float))
                else 0.0
            )
            enriched = {
                **card,
                "triage_priority": round(prio, 2),
                "triage_action": action,
                "triage_skip_confidence": round(act_conf, 4),
            }
            if prio_uncertain:
                enriched["triage_priority_uncertain"] = True
            if action == "PROMOTE_TIER2":
                promoted_scored.append((prio * 100.0 + float(card.get("edge_score") or 0.0), enriched))
            else:
                if act_conf >= 0.85:
                    high_conf_veto_syms.add(str(card.get("symbol")))
                dropped.append(enriched)
    else:
        assert raw_client is not None
        chunk_sz = _chunk_size_for_client(raw_client)
        for offset in range(0, len(ordered), chunk_sz):
            batch = ordered[offset : offset + chunk_sz]
            questions: dict[str, Any] = {}
            payload_cards: list[dict[str, Any]] = []
            for idx, card in enumerate(batch, start=1):
                payload_cards.append(_compact_card(idx, card))
                questions.update(_build_triage_item_questions(idx, card))

            state = {
                "rubric": _TRIAGE_RUBRIC,
                "macro_regime": macro_regime,
                "dxy_polarity": dxy_polarity,
                "batch_size": len(batch),
                "candidates": payload_cards,
            }
            try:
                async with asyncio.timeout(timeout_seconds):
                    resp = await raw_client.decide(state=state, questions=questions, timeout=timeout_seconds)
            except Exception as exc:
                errors.append(f"{type(exc).__name__}: {str(exc)[:100]}")
                continue

            answers = getattr(resp, "answers", None) if resp is not None else None
            if not isinstance(answers, Mapping) or not answers:
                errors.append("empty_decision_response")
                continue

            for idx, card in enumerate(batch, start=1):
                raw_ans = answers.get(f"c{idx}_action")
                action = _extract_choice_value(raw_ans)
                act_conf = _extract_answer_confidence(raw_ans)
                default_prio = float(card.get("edge_score") or 50.0)
                prio = _extract_score_value(answers.get(f"c{idx}_priority"), default_prio)
                enriched = {
                    **card,
                    "triage_priority": round(prio, 2),
                    "triage_action": action,
                    "triage_skip_confidence": round(act_conf, 4),
                }
                if action == "PROMOTE_TIER2":
                    promoted_scored.append((prio * 100.0 + float(card.get("edge_score") or 0.0), enriched))
                else:
                    if act_conf >= 0.85:
                        high_conf_veto_syms.add(str(card.get("symbol")))
                    dropped.append(enriched)

    if errors and not promoted_scored and not dropped:
        return {
            "triage_mode": "deterministic_fallback",
            "promoted": ordered[:eff_max],
            "dropped": ordered[eff_max:],
            "errors": errors,
        }

    promoted_scored.sort(key=lambda pair: pair[0], reverse=True)
    promoted = [item for _, item in promoted_scored[:eff_max]]
    if len(promoted) < eff_min:
        existing_syms = {str(p.get("symbol")) for p in promoted}
        for fallback_card in ordered:
            if len(promoted) >= eff_min:
                break
            sym_str = str(fallback_card.get("symbol"))
            if sym_str in high_conf_veto_syms:
                continue
            if sym_str not in existing_syms:
                promoted.append({**fallback_card, "triage_action": "MIN_FLOOR_BACKFILL"})
                existing_syms.add(sym_str)

    promoted_syms = {str(p.get("symbol")) for p in promoted}
    final_dropped = [item for item in ordered if str(item.get("symbol")) not in promoted_syms]
    return {
        "triage_mode": "decision_model",
        "promoted": promoted,
        "dropped": final_dropped,
        "errors": errors,
    }


__all__ = ["triage_scanner_candidates"]
