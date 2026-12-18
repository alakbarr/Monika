# ==============================================================================
# File: application/analysis/tools/mixins/_system_tools_delegates.py
# ==============================================================================

"""
Delegated system, market-data, sentiment, history, and specialist subagent tool
functions for SystemToolsComponent.
"""

from __future__ import annotations

from datetime import timezone
import json
from typing import Any, Optional

from monika.application.analysis.tools.mixins.base import logger


async def _tool_get_spread_snapshot(self: Any, inp: dict) -> dict:
    from monika.application.analysis.tools.handlers.market_data_tools import handle_get_spread_snapshot

    return await handle_get_spread_snapshot(inp, session=self.session, executor=self, settings=self.settings)


async def _tool_get_multi_timeframe_summary(self: Any, inp: dict) -> dict:
    from monika.application.analysis.tools.handlers.market_data_tools import handle_get_multi_timeframe_summary

    return await handle_get_multi_timeframe_summary(inp, session=self.session, executor=self, settings=self.settings)


async def _tool_get_chart(self: Any, inp: dict) -> dict:
    from monika.application.analysis.tools.handlers.market_data_tools import handle_get_chart

    return await handle_get_chart(inp, session=self.session, executor=self, settings=self.settings)


async def _tool_get_fibonacci_levels(self: Any, inp: dict) -> dict:
    from monika.application.analysis.tools.handlers.market_data_tools import handle_get_fibonacci_levels

    return await handle_get_fibonacci_levels(inp, session=self.session, executor=self, settings=self.settings)


async def _tool_get_portfolio_exposure(self: Any, inp: dict) -> dict:
    from monika.application.analysis.tools.handlers.trade_intel import handle_get_portfolio_exposure

    return await handle_get_portfolio_exposure(inp, session=self.session, executor=self, settings=self.settings)


async def _tool_get_swap_rates(self: Any, inp: dict) -> dict:
    from monika.application.analysis.tools.handlers.trading_tools import handle_get_swap_rates

    return await handle_get_swap_rates(inp, session=self.session, executor=self, settings=self.settings)


async def _tool_get_market_regime(self: Any, inp: dict) -> dict:
    from monika.application.analysis.tools.handlers.macro_tools import handle_get_market_regime

    return await handle_get_market_regime(inp, session=self.session, executor=self, settings=self.settings)


async def _tool_run_monte_carlo_simulation(self: Any, inp: dict) -> dict:
    from monika.application.analysis.tools.handlers.trade_intel import handle_run_monte_carlo_simulation

    return await handle_run_monte_carlo_simulation(inp, session=self.session, executor=self, settings=self.settings)


async def _tool_get_weekly_macro_summary(self: Any, inp: dict) -> dict:
    from monika.application.analysis.tools.handlers.macro_tools import handle_get_weekly_macro_summary

    return await handle_get_weekly_macro_summary(inp, session=self.session, executor=self, settings=self.settings)


async def _tool_manage_cron(self: Any, inp: dict) -> dict:
    from monika.application.analysis.tools.domain.cron_tool import CronActionInput, handle_manage_cron

    input_obj = CronActionInput(**inp) if isinstance(inp, dict) else inp
    return await handle_manage_cron(input_obj, context=self)


async def _tool_query_signal_performance(self: Any, inp: dict) -> dict:
    from monika.application.analysis.tools.handlers.trade_intel import handle_query_signal_performance

    return await handle_query_signal_performance(inp, session=self.session, executor=self)


async def _tool_get_latest_risk_verdict(self: Any, inp: dict) -> dict:
    from monika.application.analysis.tools.handlers.trade_intel import handle_get_latest_risk_verdict

    return await handle_get_latest_risk_verdict(inp, session=self.session, executor=self)


async def _tool_export_debate_transcripts(self: Any, inp: dict) -> dict:
    from monika.application.analysis.tools.handlers.trade_intel import handle_export_debate_transcripts

    return await handle_export_debate_transcripts(inp, session=self.session, executor=self)


async def _tool_trigger_learning_cycle(self: Any, inp: dict) -> dict:
    from monika.application.analysis.tools.handlers.trade_intel import handle_trigger_learning_cycle

    return await handle_trigger_learning_cycle(inp, session=self.session, executor=self)


async def _tool_run_system_doctor_check(self: Any, inp: dict) -> dict:
    from monika.application.analysis.tools.handlers.system_info import handle_run_system_doctor_check

    return await handle_run_system_doctor_check(inp, session=self.session, executor=self)


async def _tool_set_trailing_stop(self: Any, inp: dict) -> dict:
    from monika.application.analysis.tools.handlers.position_mgmt import handle_set_trailing_stop

    return await handle_set_trailing_stop(inp, session=self.session, settings=self.settings, executor=self)


async def _tool_export_historical_data_csv(self: Any, inp: dict) -> dict:
    from monika.application.analysis.tools.handlers.market_data_tools import handle_export_historical_data_csv

    return await handle_export_historical_data_csv(inp, session=self.session, executor=self, settings=self.settings)


async def _tool_trigger_market_scan(self: Any, inp: dict) -> dict:
    from monika.application.analysis.tools.handlers.trade_intel import handle_trigger_market_scan

    return await handle_trigger_market_scan(inp, session=self.session, executor=self)


async def _tool_run_strategy_backtest(self: Any, inp: dict) -> dict:
    from monika.application.analysis.tools.handlers.trade_intel import handle_run_strategy_backtest

    return await handle_run_strategy_backtest(inp, session=self.session, executor=self)


async def _tool_get_retail_sentiment(self: Any, inp: dict) -> dict:
    import monika.application.analysis.tools.mixins.system_tools as _sys_mod

    cfg_val = await _sys_mod._get_tool_submission_store().get_system_config_value(
        "binance_sentiment_latest", tx=self.session
    )

    if not cfg_val:
        return {"error": "Retail sentiment data not available. Ensure cycle scheduler has run."}
    try:
        return json.loads(cfg_val)
    except Exception as e:
        return {"error": f"Parse error: {e}"}


async def _tool_get_forex_sentiment(self: Any, inp: dict) -> dict:
    import monika.application.analysis.tools.mixins.system_tools as _sys_mod

    store = _sys_mod._get_tool_submission_store()
    cfg_val = await store.get_system_config_value_safe("myfxbook_sentiment_latest", tx=self.session)

    if not cfg_val:
        fxssi_val = await store.get_system_config_value_safe("fxssi_sentiment_latest", tx=self.session)
        if fxssi_val:
            try:
                return json.loads(fxssi_val)
            except Exception as exc:
                logger.debug("FXSSI JSON parse skipped: %s", exc)
        return {"error": "Forex sentiment data not available. Ensure cycle scheduler has run."}
    try:
        return json.loads(cfg_val)
    except Exception as e:
        return {"error": f"Parse error: {e}"}


async def _tool_get_fxssi_sentiment(self: Any, inp: dict) -> dict:
    import monika.application.analysis.tools.mixins.system_tools as _sys_mod

    cfg_val = await _sys_mod._get_tool_submission_store().get_system_config_value(
        "fxssi_sentiment_latest", tx=self.session
    )

    if not cfg_val:
        return {"error": "FXSSI sentiment data not available. Ensure cycle scheduler has run."}
    try:
        return json.loads(cfg_val)
    except Exception as e:
        return {"error": f"Parse error: {e}"}


async def _tool_get_fundamental_brief(self: Any, inp: dict) -> dict:
    import monika.application.analysis.tools.mixins.system_tools as _sys_mod

    row = await _sys_mod._get_tool_submission_store().get_latest_fundamental_brief(tx=self.session)

    if row is None or row.generated_at is None:
        return {"error": "No fundamental brief found. Stage 1 must run first."}

    structured = json.loads(row.structured_json) if row.structured_json else {}

    now = _sys_mod.clock.now()
    gen_at = row.generated_at
    if gen_at.tzinfo is None:
        gen_at = gen_at.replace(tzinfo=timezone.utc)
    age_hours = (now - gen_at).total_seconds() / 3600

    valid_until = row.valid_until
    if valid_until is not None and valid_until.tzinfo is None:
        valid_until = valid_until.replace(tzinfo=timezone.utc)
    is_stale = valid_until is not None and now > valid_until

    max_critical = float(self.settings.get("data_quality", {}).get("max_brief_age_analysis_hours", 12.0))
    max_warning = float(self.settings.get("data_quality", {}).get("max_brief_age_execution_hours", 10.0))
    if max_warning >= max_critical:
        max_warning = min(10.0, max_critical - 1.0)

    staleness_warning = ""
    if age_hours > max_critical:
        staleness_warning = f"\n\n[DARURAT] CRITICAL: Brief is {age_hours:.1f}h old (limit: {max_critical}h). MANDATORY WAIT for all assets. Do not submit BUY/SELL."
    elif age_hours > max_warning:
        staleness_warning = f"\n\n[PERINGATAN] STALE: Brief is {age_hours:.1f}h old (limit: {max_warning}h). High-impact events may have occurred. Be extra cautious and do not enter on macro-dependent setups."
    elif age_hours > 2:
        staleness_warning = (
            f"\n\n[INFO] Brief is {age_hours:.1f}h old. Cross-validate macro assumptions with recent price action."
        )

    return {
        "brief_id": row.brief_id,
        "generated_at": row.generated_at.isoformat(),
        "valid_until": row.valid_until.isoformat() if row.valid_until else None,
        "age_hours": round(age_hours, 1),
        "is_stale": is_stale,
        "staleness_warning": staleness_warning,
        **structured,
    }


async def _tool_get_price_history(self: Any, inp: dict) -> dict:
    import monika.application.analysis.tools.mixins.system_tools as _sys_mod

    symbol = self._resolve_symbol(inp) or inp.get("symbol")
    if not symbol:
        return {"error": "Missing required parameter 'symbol'"}
    timeframe = inp.get("timeframe", "H1")
    limit = min(inp.get("limit", 50), 200)

    rows = await _sys_mod._get_tool_submission_store().list_recent_price_bars(
        symbol=symbol,
        timeframe=timeframe,
        as_of=_sys_mod.clock.now(),
        limit=limit,
        tx=self.session,
    )

    rows = list(reversed(rows))

    if not rows:
        return {"symbol": symbol, "timeframe": timeframe, "count": 0, "bars": [], "csv_data": "", "status": "no_data"}

    header = "time,open,high,low,close,volume\n"
    bars = [
        {
            "time": r.timestamp.isoformat() if r.timestamp is not None else "",
            "open": r.open,
            "high": r.high,
            "low": r.low,
            "close": r.close,
            "volume": r.volume,
        }
        for r in rows
    ]
    lines = [f"{b['time']},{b['open']},{b['high']},{b['low']},{b['close']},{b['volume']}" for b in bars]
    return {
        "symbol": symbol,
        "timeframe": timeframe,
        "count": len(rows),
        "bars": bars,
        "csv_data": header + "\n".join(lines),
    }


async def _tool_propose_action(self: Any, inp: dict) -> dict:
    """Propose manual action requiring confirmation."""
    from monika.application.analysis.tools.handlers.position_mgmt import handle_propose_action

    return await handle_propose_action(inp, session=self.session, executor=self)


async def execute_delegate_specialist_analysis(
    inp: dict,
    *,
    settings: Optional[dict] = None,
    session: Optional[Any] = None,
    parent_messages: Any = None,
    parent_sys_prompt: Any = None,
) -> dict:
    """Execute delegated specialist analysis in isolated subagent harness."""
    from monika.application.analysis.subagent.isolated_harness import (
        MAX_SUBAGENT_DEPTH,
        IsolatedSubagentRunner,
        _subagent_depth,
    )
    import monika.application.analysis.tools.mixins.system_tools as _sys_mod

    if _subagent_depth.get() >= MAX_SUBAGENT_DEPTH:
        logger.warning("[SystemTools] Subagent delegation depth exceeded. Failing closed.")
        return {
            "status": "error",
            "specialist_role": inp.get("specialist_role", "unknown"),
            "summary": f"Recursion blocked: maximum subagent delegation depth ({MAX_SUBAGENT_DEPTH}) reached.",
            "tool_calls_made": 0,
        }

    role = inp.get("specialist_role", "technical_specialist")
    prompt = inp.get("task_prompt", "")
    symbol = inp.get("symbol", "")
    fork_parent = inp.get("fork_parent_context", False)

    from monika.application.analysis.tools.tools_definitions import ASSET_CORE_TOOLS, MACRO_ANALYSIS_TOOLS

    effective_settings = settings or {}
    runner = IsolatedSubagentRunner(settings=effective_settings)
    task_role = None
    if role == "macro_specialist":
        client = _sys_mod._resolve_task_client("stage1_fundamental", effective_settings)
        tools = MACRO_ANALYSIS_TOOLS
        sys_prompt = "You are an institutional macro specialist. Deliver concise, evidence-grounded macro analysis."
        task_role = "stage1_fundamental"
    elif role == "sentiment_specialist":
        client = _sys_mod._resolve_task_client("specialist_sentiment", effective_settings)
        tools = MACRO_ANALYSIS_TOOLS
        sys_prompt = "You are a market sentiment specialist. Deliver concise sentiment and positioning analysis."
        task_role = "specialist_sentiment"
    elif role == "risk_specialist":
        from monika.application.analysis.prompt.prompt_compiler import PromptCompiler

        client = _sys_mod._resolve_task_client("portfolio_synthesis", effective_settings)
        tools = ASSET_CORE_TOOLS
        sys_prompt = PromptCompiler.compile_role_system_prompt(
            _sys_mod.RISK_GATE_BASE_SYSTEM_PROMPT,
            task_role="portfolio_synthesis",
            client=client,
            settings=effective_settings,
            domain_profile="trading",
            fallback_padded_prompt=_sys_mod.RISK_GATE_SYSTEM_PROMPT,
        )
        task_role = "portfolio_synthesis"
    else:
        client = _sys_mod._resolve_task_client("stage2_per_asset_primary", effective_settings)
        tools = ASSET_CORE_TOOLS
        sys_prompt = (
            "You are an SMC technical specialist. Analyze market structure, order blocks, and key liquidity zones."
        )
        task_role = "stage2_per_asset_primary"

    user_content = f"Symbol: {symbol}\nTask: {prompt}" if symbol else prompt
    messages = [{"role": "user", "content": user_content}]

    if fork_parent and parent_sys_prompt:
        sys_prompt = parent_sys_prompt

    res = await runner.run_isolated(
        role_name=role,
        llm_client=client,
        system_prompt=sys_prompt,
        messages=messages,
        tools=tools,
        stage_name="chat_delegation",
        timeout=180,
        session=session,
        fork_parent_context=bool(fork_parent and parent_messages),
        parent_messages=parent_messages,
        task_role=task_role,
    )

    return {
        "status": "success" if res.get("success") else "error",
        "specialist_role": role,
        "summary": res.get("final_text") or res.get("error", "No output"),
        "tool_calls_made": res.get("tool_calls_made", 0),
    }
