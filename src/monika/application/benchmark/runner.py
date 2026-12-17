import asyncio
import json
import logging
from datetime import datetime, timezone
from typing import Sequence, cast

from monika.core.analytics.pricing import cost_usd
from monika.domain.ports.benchmark_repository import get_benchmark_repository_port
from monika.domain.ports.runtime_ports import check_db_connectivity, commit_session, get_db_session_scope

from .config import SCORE_BLEND_DETERMINISTIC_WEIGHT, SCORE_BLEND_JUDGE_WEIGHT
from .db_access import BenchmarkToolExecutor, guarded_tool_executor
from .deterministic import score_trade_payload
from .invoker import (
    InvokeResult,
    invoke_agent,
    invoke_chat,
    invoke_custom,
    invoke_decision_model,
    invoke_json,
    invoke_text,
)
from .judge import judge_output
from .decision_model_scorer import score_decision_model
from .task_specs import TASKS
from .token_drift_tracker import PromptSnapshot, TokenDriftTracker

logger = logging.getLogger("Benchmark.Runner")

# run_agent()/UnifiedAgentLoop memakai ToolExecutor yang di-patch class-level
# (lihat db_access.guarded_tool_executor) -> WAJIB diserialkan supaya tidak
# race antar model yang jalan paralel.
_AGENT_LOCK = asyncio.Lock()


async def ensure_tables():
    """Verify database connection for benchmark execution."""
    try:
        await check_db_connectivity()
    except Exception as e:
        logger.warning("Database connectivity check failed: %s", e)


def _detect_route(model_name: str) -> str:
    m_lower = str(model_name).lower()
    if m_lower.startswith("openrouter:") or m_lower.startswith("openrouter/") or "/openrouter" in m_lower:
        return "openrouter"
    if m_lower.startswith("9router:") or m_lower.startswith("9router/") or "ninerouter" in m_lower:
        return "9router"
    if m_lower.startswith("groq:") or "groq" in m_lower:
        return "groq"
    if m_lower.startswith("gemini:") or "gemini" in m_lower:
        return "gemini"
    if m_lower.startswith("anthropic:") or "claude" in m_lower:
        return "anthropic"
    if m_lower.startswith("deepseek:") or "deepseek" in m_lower:
        return "deepseek"
    return "direct"


def _err_row(run_id, task_id, category, model_name, msg) -> dict:
    return {
        "run_id": run_id,
        "task_id": task_id,
        "category": category,
        "model_name": model_name,
        "provider": "?",
        "context_key": "?",
        "error": msg,
        "provider_route": _detect_route(model_name),
    }


async def _save_result_row(session, row: dict) -> None:
    port = get_benchmark_repository_port(session)
    if port is not None:
        await port.save_benchmark_result(row)
        await commit_session(session)


async def _build_case_once(task_id, symbol, base_settings):
    from monika.core.config.role_profiles import resolve_canonical_task_role

    canonical_id = resolve_canonical_task_role(task_id, warn=False)
    task = TASKS[canonical_id]
    per_settings = dict(base_settings)
    if symbol:
        per_settings["_benchmark_symbol"] = symbol
    async with get_db_session_scope() as session:
        ex = BenchmarkToolExecutor(session, per_settings)
        try:
            case = await task.build_case(session, per_settings, ex)
            return case, per_settings, None
        except RuntimeError as e:
            return None, per_settings, str(e)
        except Exception as e:
            logger.exception(f"[{task_id}] build_case gagal")
            return None, per_settings, f"build_case error: {e}"


async def run_one_model_for_case(
    run_id,
    task_id,
    category,
    mode,
    model_name,
    case,
    settings,
    judge_model,
    semaphore,
    judge_models: list[str] | None = None,
    mock_llm: bool = False,
):
    async with semaphore:
        async with get_db_session_scope() as session:
            role_kwargs = case.role_kwargs
            captured = None
            try:
                try:
                    if mock_llm:
                        if mode == "agent":
                            inv = InvokeResult(
                                model_name=model_name,
                                provider="mock",
                                raw_output={"decision": "wait", "confidence": 0.85},
                                input_tokens=1500,
                                output_tokens=300,
                                latency_s=0.05,
                            )
                            captured = {
                                "tool": "submit_asset_analysis",
                                "payload": {
                                    "decision": "wait",
                                    "confidence": 0.85,
                                    "rationale": "Mock analysis verified with SMC FVG structure.",
                                    "symbol": getattr(case, "context_key", "EURUSD") or "EURUSD",
                                },
                            }
                        elif mode == "chat":
                            inv = InvokeResult(
                                model_name=model_name,
                                provider="mock",
                                raw_output="Mock chat response based on account status.",
                                input_tokens=800,
                                output_tokens=150,
                                latency_s=0.04,
                            )
                            captured = {"tool": "answer_user_query", "payload": {"answer": "Mock chat response."}}
                        elif mode == "json":
                            inv = InvokeResult(
                                model_name=model_name,
                                provider="mock",
                                raw_output={
                                    "status": "approved",
                                    "confidence": 0.85,
                                    "reasoning": "Mock verification pass",
                                },
                                input_tokens=1200,
                                output_tokens=250,
                                latency_s=0.05,
                            )
                        elif mode == "text":
                            inv = InvokeResult(
                                model_name=model_name,
                                provider="mock",
                                raw_output="Mock synthesized macro report based on golden fixtures.",
                                input_tokens=2500,
                                output_tokens=500,
                                latency_s=0.06,
                            )
                        elif mode == "decision_model":
                            inv = InvokeResult(
                                model_name=model_name,
                                provider="mock",
                                raw_output=case.expected_answers or {"status": "ok"},
                                input_tokens=400,
                                output_tokens=80,
                                latency_s=0.02,
                            )
                        elif mode == "custom":
                            inv = InvokeResult(
                                model_name=model_name,
                                provider="mock",
                                raw_output={"passed": True, "verdict": "PROCEED", "risk_pct": 1.0},
                                input_tokens=1000,
                                output_tokens=200,
                                latency_s=0.04,
                            )
                        else:
                            inv = InvokeResult(
                                model_name=model_name,
                                provider="mock",
                                raw_output="Mock default.",
                                input_tokens=500,
                                output_tokens=100,
                                latency_s=0.03,
                            )
                    elif mode == "agent":
                        async with _AGENT_LOCK:
                            with guarded_tool_executor() as box:
                                inv = await invoke_agent(
                                    model_name,
                                    settings,
                                    session,
                                    case.system_prompt,
                                    case.user_prompt,
                                    case.tools,
                                    case.stage_name,
                                    **role_kwargs,
                                )
                                captured = box.get("result")
                    elif mode == "chat":
                        async with _AGENT_LOCK:
                            with guarded_tool_executor() as box:
                                inv = await invoke_chat(
                                    model_name,
                                    settings,
                                    case.system_prompt,
                                    case.history or [],
                                    case.user_prompt,
                                    case.tools,
                                    **role_kwargs,
                                )
                                captured = box.get("result")
                    elif mode == "json":
                        inv = await invoke_json(
                            model_name, settings, case.system_prompt, case.user_prompt, case.schema, **role_kwargs
                        )
                    elif mode == "text":
                        inv = await invoke_text(
                            model_name, settings, case.system_prompt, case.user_prompt, **role_kwargs
                        )
                    elif mode == "custom":
                        inv = await invoke_custom(
                            model_name, settings, case.custom_fn, *case.custom_args, **role_kwargs
                        )
                    elif mode == "decision_model":
                        inv = await invoke_decision_model(
                            model_name,
                            settings,
                            state=case.state,
                            questions=case.questions,
                            prompt=case.user_prompt,
                            schema=case.schema,
                            **role_kwargs,
                        )
                    else:
                        row = _err_row(run_id, task_id, category, model_name, f"mode tidak dikenal: {mode}")
                        await _save_result_row(session, row)
                        return row
                except Exception as e:
                    logger.exception(f"[{task_id}] invoke gagal untuk {model_name}")
                    row = _err_row(run_id, task_id, category, model_name, str(e))
                    if not mock_llm:
                        await _save_result_row(session, row)
                    return row

                if captured:
                    output_for_judge = captured["payload"]
                elif isinstance(inv.raw_output, dict) and "final_text" in inv.raw_output:
                    output_for_judge = inv.raw_output.get("final_text")
                else:
                    output_for_judge = inv.raw_output

                schema_valid = (
                    bool(captured) if mode in ("agent", "chat") else bool(inv.raw_output) and inv.error is None
                )

                deterministic = None
                if category == "trade_decision" and captured and captured.get("tool") == "submit_asset_analysis":
                    try:
                        deterministic = await score_trade_payload(
                            session, settings, case.context_key, captured["payload"]
                        )
                    except Exception as e:
                        logger.debug(f"deterministic score gagal: {e}")

                judge_scores, judge_overall = ({}, None)
                if mock_llm:
                    judge_scores = {"overall": None, "mock_evaluation": True}
                    judge_overall = None
                    det_pass = None
                elif mode == "decision_model" and inv.error is None and case.expected_answers:
                    # Decision Model deterministic evaluation (Zero Generation Model judge call)
                    decision_res = score_decision_model(
                        output=inv.raw_output if isinstance(inv.raw_output, dict) else {},
                        expected=case.expected_answers,
                        latency_s=inv.latency_s,
                        questions=case.questions,
                        target_latency_ms=case.latency_target_ms,
                    )
                    judge_scores = decision_res
                    judge_overall = decision_res["overall_score"]
                elif inv.error is None and output_for_judge and mode != "decision_model":
                    try:
                        active_judges = judge_models or [judge_model]
                        if len(active_judges) > 1:
                            from .judge import judge_output_ensemble

                            judge_scores, judge_overall, _ji, _jo = await judge_output_ensemble(
                                active_judges, settings, category, case.context_summary, output_for_judge
                            )
                        else:
                            judge_scores, judge_overall, _ji, _jo = await judge_output(
                                active_judges[0], settings, category, case.context_summary, output_for_judge
                            )
                    except Exception as e:
                        logger.warning(f"judge gagal untuk {task_id}/{model_name}: {e}")

                det_pass = (
                    deterministic["pass_rate"]
                    if deterministic
                    else (
                        judge_scores.get("accuracy_score", 0.0) / 10.0
                        if mode == "decision_model" and judge_scores
                        else None
                    )
                )
                overall = None
                if mode == "decision_model" and judge_overall is not None:
                    overall = judge_overall
                elif judge_overall is not None and det_pass is not None:
                    overall = SCORE_BLEND_JUDGE_WEIGHT * judge_overall + SCORE_BLEND_DETERMINISTIC_WEIGHT * (
                        det_pass * 10
                    )
                elif judge_overall is not None:
                    overall = judge_overall
                elif det_pass is not None:
                    overall = det_pass * 10

                actual_cached = getattr(inv, "cached_tokens", 0) or 0
                thinking_tok = getattr(inv, "thinking_tokens", 0) or 0
                route = _detect_route(model_name)

                try:
                    cost_no_cache = cost_usd(
                        model_name,
                        inv.input_tokens or 0,
                        inv.output_tokens or 0,
                        cached_tokens=0,
                    )
                except Exception as e:
                    logger.warning(f"Cost calculation (no-cache) failed for {model_name}: {e}")
                    cost_no_cache = 0.0

                try:
                    cost_with_cache = cost_usd(
                        model_name,
                        inv.input_tokens or 0,
                        inv.output_tokens or 0,
                        cached_tokens=actual_cached,
                    )
                except Exception as e:
                    logger.warning(f"Cost calculation (with-cache) failed for {model_name}: {e}")
                    cost_with_cache = cost_no_cache

                cost = cost_with_cache if actual_cached > 0 else cost_no_cache

                try:
                    drift_tracker = settings.get("_token_drift_tracker")
                    if isinstance(drift_tracker, TokenDriftTracker):
                        snap = PromptSnapshot.from_prompts(
                            stage_name=task_id,
                            system_prompt=str(getattr(case, "system_prompt", "") or ""),
                            user_prompt=str(getattr(case, "user_prompt", "") or ""),
                            model=model_name,
                            role=str(getattr(case, "task_role", "") or ""),
                            actual_input_tokens=inv.input_tokens or None,
                            cached_tokens=actual_cached,
                        )
                        drift_rep = drift_tracker.record_run(snap)
                        if drift_rep.is_drift_detected or drift_rep.is_cache_invalidated:
                            logger.warning(f"[{task_id}/{model_name}] Token drift alert: {drift_rep.violations}")
                except Exception as drift_err:
                    logger.debug(f"[{task_id}] Token drift tracking skipped: {drift_err}")

                row = {
                    "run_id": run_id,
                    "task_id": task_id,
                    "category": category,
                    "model_name": model_name,
                    "provider": inv.provider,
                    "context_key": case.context_key,
                    "input_tokens": inv.input_tokens or 0,
                    "output_tokens": inv.output_tokens or 0,
                    "cached_tokens": actual_cached,
                    "thinking_tokens": thinking_tok,
                    "provider_route": route,
                    "cost_usd": round(cost, 6),
                    "cost_usd_no_cache": round(cost_no_cache, 6),
                    "cost_usd_with_cache": round(cost_with_cache, 6),
                    "latency_s": round(inv.latency_s, 2),
                    "schema_valid": schema_valid,
                    "deterministic_score": det_pass,
                    "judge_scores_json": json.dumps(judge_scores),
                    "judge_overall": judge_overall,
                    "overall_score": overall,
                    "raw_output": json.dumps(output_for_judge, default=str)[:8000] if output_for_judge else None,
                    "error": inv.error,
                }
                if not mock_llm:
                    await _save_result_row(session, row)
                logger.info(
                    f"[{task_id}] {model_name}: cost=${cost:.5f} (no-cache=${cost_no_cache:.5f}, with-cache=${cost_with_cache:.5f}) "
                    f"tok={inv.input_tokens}/{inv.output_tokens} score={overall} err={inv.error}"
                )

                try:
                    from monika.application.analysis.event_broadcaster import emit_analysis_event

                    emit_analysis_event(
                        "benchmark_model_done",
                        {
                            "run_id": run_id,
                            "task_id": task_id,
                            "model_name": model_name,
                            "provider_route": route,
                            "score": round(overall, 3) if overall is not None else None,
                            "latency_s": round(inv.latency_s, 2),
                            "cost_usd_no_cache": round(cost_no_cache, 6),
                            "cost_usd_with_cache": round(cost_with_cache, 6),
                            "input_tokens": inv.input_tokens or 0,
                            "output_tokens": inv.output_tokens or 0,
                            "cached_tokens": actual_cached,
                            "schema_valid": schema_valid,
                            "error": inv.error,
                        },
                    )
                except Exception as exc:
                    logger.debug("Benchmark failure audit event skipped: %s", exc)

                return row
            except Exception as e:
                logger.exception(f"[{task_id}] unhandled error in benchmark post-processing for {model_name}")
                row = _err_row(run_id, task_id, category, model_name, str(e)[:200])
                try:
                    if not mock_llm:
                        await _save_result_row(session, row)
                except Exception as exc:
                    logger.debug("Benchmark result row save skipped: %s", exc)
                return row


async def run_benchmark(
    task_ids: list[str],
    model_names: list[str],
    symbols: list[str] | None = None,
    judge_model: str = "claude-sonnet-5",
    reference_model: str = "claude-sonnet-5",
    concurrency: int = 4,
    judge_models: list[str] | None = None,
    use_fixtures: bool = False,
    mock_llm: bool = False,
) -> int:
    from monika.core.config.settings import load_all_config

    base_settings = load_all_config()
    base_settings["_benchmark_reference_model"] = reference_model
    base_settings["_use_fixtures"] = use_fixtures or base_settings.get("benchmark", {}).get("use_fixtures", False)
    base_settings["_token_drift_tracker"] = TokenDriftTracker()
    semaphore = asyncio.Semaphore(concurrency)

    if mock_llm:
        run_id = 0
    else:
        await ensure_tables()
        async with get_db_session_scope() as session:
            port = get_benchmark_repository_port(session)
            if port is None:
                raise RuntimeError("BenchmarkRepositoryPort not registered")
            run_id_str = await port.create_benchmark_run(
                {
                    "judge_model": (", ".join(judge_models) if judge_models else judge_model),
                    "reference_model": reference_model,
                    "tasks_json": json.dumps(task_ids),
                    "models_json": json.dumps(model_names),
                }
            )
            await commit_session(session)
            run_id = int(run_id_str)

    syms = symbols or [None]
    jobs = []
    for task_id in task_ids:
        task = TASKS[task_id]
        for symbol in syms:
            case, per_settings, build_err = await _build_case_once(task_id, symbol, base_settings)
            if build_err:
                logger.warning(f"[{task_id}/{symbol}] dilewati: {build_err}")
                async with get_db_session_scope() as session:
                    await _save_result_row(session, _err_row(run_id, task_id, task.category, "ALL", build_err))
                continue
            for model_name in model_names:
                jobs.append(
                    run_one_model_for_case(
                        run_id,
                        task_id,
                        task.category,
                        task.mode,
                        model_name,
                        case,
                        per_settings,
                        judge_model,
                        semaphore,
                        judge_models=judge_models,
                        mock_llm=mock_llm,
                    )
                )
    results = await asyncio.gather(*jobs, return_exceptions=True)
    for idx, res in enumerate(results):
        if isinstance(res, Exception):
            logger.error(f"Benchmark job {idx} raised uncaught exception: {res}")

    if not mock_llm:
        async with get_db_session_scope() as session:
            import monika.core.primitives.clock as clock

            port = get_benchmark_repository_port(session)
            if port is not None:
                await port.update_benchmark_run(str(run_id), {"finished_at": clock.now()})
                await commit_session(session)
    return run_id
