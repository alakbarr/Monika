"""CLI evaluation and deterministic point-in-time LLM replay commands."""

from __future__ import annotations

import json
from typing import Any

from monika.application.evals.llm_replay import (
    load_replay_record_via_port,
    run_decision_replay,
    summarize_results,
)
from monika.interfaces.cli.theme import stamp_err, stamp_info, stamp_ok


async def _cmd_eval(args: Any) -> int:
    """Dispatch `monika eval` subcommands."""
    action = getattr(args, "eval_action", None)
    if action != "replay":
        from monika.interfaces.cli.context import cli_main

        cli_main.get_console().print(f"{stamp_err('ERR')} Unknown eval action: {action!r}. Try `monika eval replay`.")
        return 1
    return await _cmd_eval_replay(args)


async def _cmd_eval_replay(args: Any) -> int:
    """Run deterministic decision-turn LLM replay for stored analysis IDs."""
    from monika.interfaces.cli.context import cli_main

    cli_main.silence_cli_console_logs()
    console = cli_main.get_console()
    await cli_main.init_db()
    settings = cli_main.load_all_config()

    analysis_ids = [int(aid) for aid in (getattr(args, "analysis_ids", None) or [])]
    if not analysis_ids:
        console.print(f"{stamp_err('ERR')} Provide at least one --analysis-id.")
        return 1

    model_name = getattr(args, "model", None) or "gemini-3-flash"
    from monika.domain.ports.runtime_ports import create_llm_client, make_role_config

    provider = create_llm_client(model_name, settings, make_role_config(task_role="stage2_per_asset_primary"))
    results = []
    async with cli_main.get_session() as session:
        for aid in analysis_ids:
            record = await load_replay_record_via_port(session, aid)
            if record is None:
                console.print(f"{stamp_info('SKIP')} Analysis #{aid} not found.")
                continue
            res = await run_decision_replay(record=record, provider=provider, tools=[], system_prompt="")
            results.append(res)

    summary = summarize_results(results)
    console.print(f"{stamp_ok('REPLAY')} {json.dumps(summary, indent=2, default=str)}")
    return 0
