import re
import statistics
from types import SimpleNamespace
from typing import Any, Dict, List, Optional

from monika.core.config.risk_defaults import DEFAULT_MIN_RR_RATIO
from monika.domain.ports.benchmark_repository import get_benchmark_repository_port
from monika.domain.ports.runtime_ports import get_db_session_scope


async def build_report(run_id: int) -> str:
    async with get_db_session_scope() as session:
        port = get_benchmark_repository_port(session)
        raw_rows = await port.get_benchmark_results(str(run_id)) if port is not None else []
    if not raw_rows:
        return "Tidak ada hasil."
    rows = [SimpleNamespace(**r) for r in raw_rows]

    by_task: dict[str, list[Any]] = {}
    for r in rows:
        by_task.setdefault(r.task_id, []).append(r)

    lines = [f"# Laporan LLM Benchmark - run #{run_id}\n"]
    per_model_agg: dict[str, dict] = {}

    for task_id, results in sorted(by_task.items()):
        lines.append(f"\n## {task_id}\n")
        lines.append("| Model | Score | Det.Pass | Token in/out | Cost $ | Latency s | Error |")
        lines.append("|---|---|---|---|---|---|---|")
        for r in sorted(results, key=lambda x: (x.overall_score is None, -(x.overall_score or 0))):
            score = f"{r.overall_score:.1f}" if r.overall_score is not None else "-"
            det = f"{r.deterministic_score:.0%}" if r.deterministic_score is not None else "-"
            err = (r.error or "")[:60]
            in_tok = r.input_tokens or 0
            out_tok = r.output_tokens or 0
            cost_val = r.cost_usd or 0.0
            lat_val = r.latency_s or 0.0
            lines.append(
                f"| {r.model_name} | {score} | {det} | {in_tok}/{out_tok} | {cost_val:.5f} | {lat_val:.1f} | {err} |"
            )
            agg = per_model_agg.setdefault(r.model_name, {"scores": [], "cost": 0.0, "success": 0, "total": 0})
            agg["total"] += 1
            agg["cost"] += r.cost_usd or 0.0
            if r.error is None and r.schema_valid is not False:
                agg["success"] += 1
                if r.overall_score is not None:
                    agg["scores"].append(r.overall_score)
                else:
                    agg["scores"].append(0.0)
            else:
                agg["scores"].append(0.0)

    lines.append("\n## Leaderboard (semua task yang diuji)\n")
    lines.append("| Model | Avg Score | Success Rate | Total Cost $ | Quality/$ |")
    lines.append("|---|---|---|---|---|")
    board = []
    for model, agg in per_model_agg.items():
        avg_score = statistics.mean(agg["scores"]) if agg["scores"] else 0.0
        sr = agg["success"] / agg["total"] if agg["total"] else 0.0
        qpd = avg_score / agg["cost"] if agg["cost"] > 0 else float("inf")
        board.append((model, avg_score, sr, agg["cost"], qpd))
    for model, avg_score, sr, cost, qpd in sorted(board, key=lambda x: (-x[1], -x[2], x[3])):
        qpd_str = "inf (gratis)" if qpd == float("inf") else f"{qpd:.1f}"
        lines.append(f"| {model} | {avg_score:.2f} | {sr:.0%} | {cost:.4f} | {qpd_str} |")
    return "\n".join(lines)


def score_stage1_fundamental(payload: Optional[Dict[str, Any]], meta: Dict[str, Any]) -> Dict[str, Any]:
    """Evaluate Stage 1 Fundamental Brief deterministically across 4 pillars (0-100)."""
    breakdown: Dict[str, Any] = {}
    if not payload:
        return {
            "grounding_score": 0.0,
            "invalidation_score": 0.0,
            "priced_in_score": 0.0,
            "efficiency_score": 0.0,
            "total_score": 0.0,
            "breakdown": {"error": "No captured payload"},
        }

    narrative = str(payload.get("macro_narrative") or "")
    grounding_checks = {
        "cites_dxy": bool(re.search(r"dxy|dollar index|usd index", narrative, re.I)),
        "cites_nfp_labor": bool(re.search(r"nfp|non-farm|payrolls|unemployment|labor", narrative, re.I)),
        "cites_treasury_yields": bool(re.search(r"10y|treasury|yield|spread|gilts|bund", narrative, re.I)),
        "cites_vix_sentiment": bool(re.search(r"vix|volatility|fear|sentiment", narrative, re.I)),
        "cites_fedwatch_rates": bool(re.search(r"fedwatch|fomc|ecb|boj|boe|rate|hold|cut|hike", narrative, re.I)),
        "cites_energy_geopolitics": bool(re.search(r"wti|brent|oil|opec|energy|geopolit", narrative, re.I)),
    }
    grounding_pts = sum(5.0 for passed in grounding_checks.values() if passed)
    breakdown["grounding"] = {"points": grounding_pts, "checks": grounding_checks}

    inval_conditions = payload.get("invalidation_conditions") or {}
    biases = payload.get("currency_bias") or {}
    non_neutral = [c for c, b in biases.items() if str(b).lower() not in ("neutral", "none")]
    valid_invals = 0
    total_expected = max(1, len(non_neutral))
    for curr in non_neutral:
        cond_text = str(inval_conditions.get(curr) or "")
        if len(cond_text) >= 40 and re.search(r"\d+(\.\d+)?|%|bps", cond_text):
            valid_invals += 1
    inval_pts = round((valid_invals / total_expected) * 25.0, 1)
    breakdown["invalidation"] = {
        "points": inval_pts,
        "valid_invalidation_count": valid_invals,
        "total_required": total_expected,
    }

    priced_pts = 0.0
    priced_in = payload.get("priced_in_assessment") or {}
    counter_thesis = str(payload.get("strongest_counter_thesis") or "")
    has_dominant = len(str(priced_in.get("dominant_driver") or "")) >= 15
    has_score = isinstance(priced_in.get("priced_in_score"), (int, float)) and 1 <= priced_in["priced_in_score"] <= 10
    has_stn = str(priced_in.get("sell_the_news_risk") or "").lower() in (
        "high",
        "medium",
        "low",
        "not_applicable",
    )
    if has_dominant:
        priced_pts += 4.0
    if has_score:
        priced_pts += 4.0
    if has_stn:
        priced_pts += 4.0
    counter_len = len(counter_thesis)
    if counter_len >= 50:
        priced_pts += 7.0
        if re.search(r"\d+(\.\d+)?|close|break|reversal|above|below", counter_thesis, re.I):
            priced_pts += 6.0
    elif counter_len >= 20:
        priced_pts += 4.0
    breakdown["priced_in_and_counter"] = {
        "points": priced_pts,
        "has_dominant_driver": has_dominant,
        "has_valid_score": has_score,
        "counter_thesis_length": counter_len,
    }

    latency_s = float(meta.get("latency_s") or 0.0)
    lat_pts = 10.0 if latency_s <= 60.0 else (0.0 if latency_s >= 600.0 else 10.0 * (1.0 - (latency_s - 60.0) / 540.0))
    total_tokens = int(meta.get("input_tokens", 0)) + int(meta.get("output_tokens", 0))
    tok_pts = 10.0 if total_tokens <= 40000 else max(0.0, 10.0 * (1.0 - (total_tokens - 40000) / 60000))
    eff_pts = round(lat_pts, 1) + round(tok_pts, 1)
    breakdown["efficiency"] = {"points": eff_pts, "latency_s": latency_s, "total_tokens": total_tokens}

    total_stage1 = round(grounding_pts + inval_pts + priced_pts + eff_pts, 1)
    return {
        "grounding_score": grounding_pts,
        "invalidation_score": inval_pts,
        "priced_in_score": priced_pts,
        "efficiency_score": eff_pts,
        "total_score": min(100.0, total_stage1),
        "breakdown": breakdown,
    }


def score_stage2_per_asset(
    payload: Optional[Dict[str, Any]],
    meta: Dict[str, Any],
    sizing_info: Optional[Dict[str, Any]] = None,
) -> Dict[str, Any]:
    """Evaluate Stage 2 Per-Asset output deterministically using SSoT min_rr_ratio."""
    if not payload:
        return {
            "risk_math_score": 0.0,
            "structural_grounding_score": 0.0,
            "decision_discipline_score": 0.0,
            "execution_sizing_score": 0.0,
            "total_score": 0.0,
            "breakdown": {"error": "No captured payload"},
        }

    decision = str(payload.get("decision") or "").lower()
    risk_pts = 0.0
    if decision in ("buy", "sell"):
        ec = payload.get("entry_condition") or {}
        entry = ec.get("price") if isinstance(ec, dict) else None
        sl = payload.get("stop_loss")
        tp = payload.get("take_profit")
        if isinstance(entry, (int, float)) and isinstance(sl, (int, float)) and isinstance(tp, (int, float)):
            if (decision == "buy" and sl < entry < tp) or (decision == "sell" and tp < entry < sl):
                risk_pts += 15.0
                sl_dist = abs(entry - sl)
                tp_dist = abs(tp - entry)
                if sl_dist > 0 and (tp_dist / sl_dist) >= DEFAULT_MIN_RR_RATIO:
                    risk_pts += 20.0
    elif decision in ("wait", "avoid"):
        rationale = str(payload.get("rationale") or "")
        if len(rationale) >= 60:
            risk_pts += 35.0

    rationale = str(payload.get("rationale") or "")
    struct_pts = 0.0
    if re.search(r"fvg|order block|ob|liquidity|sweep|bos|choch|support|resistance|fibonacci", rationale, re.I):
        struct_pts += 15.0
    conf_score = payload.get("confluence_score")
    if isinstance(conf_score, (int, float)) and 0 <= conf_score <= 20:
        struct_pts += 10.0

    disc_pts = 0.0
    if payload.get("invalidation_price") is not None:
        disc_pts += 10.0
    if payload.get("reevaluation_trigger"):
        disc_pts += 10.0

    latency_s = float(meta.get("latency_s") or 0.0)
    lat_pts = 10.0 if latency_s <= 60.0 else (0.0 if latency_s >= 600.0 else 10.0 * (1.0 - (latency_s - 60.0) / 540.0))
    suggested_lots = (sizing_info or {}).get("suggested_lots")
    exec_pts = round(lat_pts, 1)
    if decision in ("buy", "sell"):
        if suggested_lots is not None and suggested_lots > 0:
            exec_pts += 10.0
        elif payload.get("stop_loss"):
            exec_pts += 8.0
    else:
        exec_pts += 10.0

    total_stage2 = round(risk_pts + struct_pts + disc_pts + exec_pts, 1)
    return {
        "risk_math_score": risk_pts,
        "structural_grounding_score": struct_pts,
        "decision_discipline_score": disc_pts,
        "execution_sizing_score": exec_pts,
        "total_score": min(100.0, total_stage2),
        "breakdown": {"decision": decision, "min_rr_ratio": DEFAULT_MIN_RR_RATIO},
    }


def compute_composite_benchmark_score(stage1_score: float, stage2_score: float) -> float:
    """Weighted composite benchmark score: 40% Stage 1 + 60% Stage 2."""
    return round((0.40 * stage1_score) + (0.60 * stage2_score), 1)


def generate_leaderboard_data(
    stage1_results: List[Dict[str, Any]], stage2_results: List[Dict[str, Any]]
) -> List[Dict[str, Any]]:
    """Merge Stage 1 and Stage 2 benchmark outputs and rank models deterministically."""
    s1_map = {r.get("name"): r for r in stage1_results}
    s2_map = {r.get("name"): r for r in stage2_results}
    all_names = list(dict.fromkeys(list(s1_map.keys()) + list(s2_map.keys())))
    leaderboard: List[Dict[str, Any]] = []

    for name in all_names:
        s1 = s1_map.get(name, {})
        s2 = s2_map.get(name, {})
        disp_name = s1.get("display_name") or s2.get("display_name") or name
        s1_eval = score_stage1_fundamental(s1.get("captured_payload"), s1)
        s2_payload = s2.get("captured_payload")
        s2_eval = score_stage2_per_asset(s2_payload, s2, s2.get("sizing_result"))
        composite = compute_composite_benchmark_score(s1_eval["total_score"], s2_eval["total_score"])
        leaderboard.append(
            {
                "name": name,
                "display_name": disp_name,
                "composite_score": composite,
                "stage1_score": s1_eval["total_score"],
                "stage2_score": s2_eval["total_score"],
                "stage1_eval": s1_eval,
                "stage2_eval": s2_eval,
                "decision_s2": (s2_payload or {}).get("decision", "n/a"),
                "total_latency_s": round(float(s1.get("latency_s", 0)) + float(s2.get("latency_s", 0)), 1),
                "total_cost_usd": round(float(s1.get("cost_usd", 0)) + float(s2.get("cost_usd", 0)), 4),
            }
        )

    leaderboard.sort(key=lambda x: (x["composite_score"], -x["total_latency_s"]), reverse=True)
    for rank, entry in enumerate(leaderboard, 1):
        entry["rank"] = rank
    return leaderboard


def generate_leaderboard_markdown(leaderboard: List[Dict[str, Any]]) -> str:
    """Format ranked leaderboard into GitHub-flavored Markdown."""
    lines = [
        "# Monika LLM Trading Benchmark — Leaderboard",
        "",
        "| Rank | Model | Composite Score | Stage 1 (Macro) | Stage 2 (Execution) | Decision | Total Latency | Cost (USD) |",
        "| :---: | :--- | :---: | :---: | :---: | :---: | :---: | :---: |",
    ]
    for item in leaderboard:
        lines.append(
            f"| {item['rank']} | **{item['display_name']}** | **{item['composite_score']:.1f}** | "
            f"{item['stage1_score']:.1f} | {item['stage2_score']:.1f} | "
            f"`{str(item['decision_s2']).upper()}` | {item['total_latency_s']}s | ${item['total_cost_usd']:.4f} |"
        )
    return "\n".join(lines)
