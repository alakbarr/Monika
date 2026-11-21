import statistics
from types import SimpleNamespace
from typing import Any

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
