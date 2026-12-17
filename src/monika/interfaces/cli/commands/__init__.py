# ==============================================================================
# File: interfaces/cli/commands/__init__.py
# ==============================================================================

"""
CLI Subcommands and Handlers Registry for Monika.
"""

from __future__ import annotations

import importlib
from typing import TYPE_CHECKING, Any

if TYPE_CHECKING:
    from monika.interfaces.cli.commands.analysis_ctrl import (
        _cmd_analyze,
        _cmd_ask,
        _cmd_backtest,
        _cmd_backup,
        _cmd_stress_test,
    )
    from monika.interfaces.cli.commands.auth_ctrl import handle_auth_command
    from monika.interfaces.cli.commands.benchmark_ctrl import (
        _cmd_benchmark,
        _cmd_benchmark_history,
        _cmd_benchmark_leaderboard,
        _cmd_benchmark_models,
        _cmd_benchmark_run,
        _cmd_benchmark_tasks,
    )
    from monika.interfaces.cli.commands.config_ctrl import (
        _cmd_config,
        _cmd_config_edit,
        _cmd_config_get,
        _cmd_config_set,
        _cmd_config_show,
        _cmd_config_unset,
        _cmd_onboarding,
    )
    from monika.interfaces.cli.commands.daemon_ctrl import (
        _acli_run,
        _cmd_chat,
        _cmd_kill,
        _cmd_pause,
        _cmd_positions,
        _cmd_resume,
        _cmd_status,
        _cmd_stop,
        _cmd_tui,
        _cmd_unsuspend,
    )
    from monika.interfaces.cli.commands.eval_ctrl import _cmd_eval
    from monika.interfaces.cli.commands.inspect_ctrl import (
        _cmd_doctor,
        _cmd_logs,
        _cmd_profile,
        _cmd_sessions,
        _cmd_setup,
        _cmd_sync_ea,
    )
    from monika.interfaces.cli.commands.models_ctrl import _cmd_models, _cmd_providers
    from monika.interfaces.cli.commands.parser import MonikaArgumentParser, parse_args

_LAZY_EXPORTS: dict[str, tuple[str, str]] = {
    "MonikaArgumentParser": ("parser", "MonikaArgumentParser"),
    "parse_args": ("parser", "parse_args"),
    "handle_auth_command": ("auth_ctrl", "handle_auth_command"),
    "_cmd_eval": ("eval_ctrl", "_cmd_eval"),
    "_cmd_status": ("daemon_ctrl", "_cmd_status"),
    "_cmd_pause": ("daemon_ctrl", "_cmd_pause"),
    "_cmd_resume": ("daemon_ctrl", "_cmd_resume"),
    "_cmd_unsuspend": ("daemon_ctrl", "_cmd_unsuspend"),
    "_cmd_kill": ("daemon_ctrl", "_cmd_kill"),
    "_cmd_stop": ("daemon_ctrl", "_cmd_stop"),
    "_cmd_positions": ("daemon_ctrl", "_cmd_positions"),
    "_acli_run": ("daemon_ctrl", "_acli_run"),
    "_cmd_tui": ("daemon_ctrl", "_cmd_tui"),
    "_cmd_chat": ("daemon_ctrl", "_cmd_chat"),
    "_cmd_config_show": ("config_ctrl", "_cmd_config_show"),
    "_cmd_config_set": ("config_ctrl", "_cmd_config_set"),
    "_cmd_config_get": ("config_ctrl", "_cmd_config_get"),
    "_cmd_config_unset": ("config_ctrl", "_cmd_config_unset"),
    "_cmd_config_edit": ("config_ctrl", "_cmd_config_edit"),
    "_cmd_onboarding": ("config_ctrl", "_cmd_onboarding"),
    "_cmd_config": ("config_ctrl", "_cmd_config"),
    "_cmd_sessions": ("inspect_ctrl", "_cmd_sessions"),
    "_cmd_logs": ("inspect_ctrl", "_cmd_logs"),
    "_cmd_doctor": ("inspect_ctrl", "_cmd_doctor"),
    "_cmd_setup": ("inspect_ctrl", "_cmd_setup"),
    "_cmd_sync_ea": ("inspect_ctrl", "_cmd_sync_ea"),
    "_cmd_profile": ("inspect_ctrl", "_cmd_profile"),
    "_cmd_models": ("models_ctrl", "_cmd_models"),
    "_cmd_providers": ("models_ctrl", "_cmd_providers"),
    "_cmd_ask": ("analysis_ctrl", "_cmd_ask"),
    "_cmd_analyze": ("analysis_ctrl", "_cmd_analyze"),
    "_cmd_backtest": ("analysis_ctrl", "_cmd_backtest"),
    "_cmd_stress_test": ("analysis_ctrl", "_cmd_stress_test"),
    "_cmd_backup": ("analysis_ctrl", "_cmd_backup"),
    "_cmd_benchmark_run": ("benchmark_ctrl", "_cmd_benchmark_run"),
    "_cmd_benchmark_leaderboard": ("benchmark_ctrl", "_cmd_benchmark_leaderboard"),
    "_cmd_benchmark_history": ("benchmark_ctrl", "_cmd_benchmark_history"),
    "_cmd_benchmark_tasks": ("benchmark_ctrl", "_cmd_benchmark_tasks"),
    "_cmd_benchmark_models": ("benchmark_ctrl", "_cmd_benchmark_models"),
    "_cmd_benchmark": ("benchmark_ctrl", "_cmd_benchmark"),
}


def __getattr__(name: str) -> Any:
    target = _LAZY_EXPORTS.get(name)
    if target is None:
        raise AttributeError(f"module '{__name__}' has no attribute '{name}'")
    mod_name, attr_name = target
    mod = importlib.import_module(f"monika.interfaces.cli.commands.{mod_name}")
    val = getattr(mod, attr_name)
    globals()[name] = val
    return val


__all__ = [
    "MonikaArgumentParser",
    "parse_args",
    "handle_auth_command",
    "_cmd_eval",
    "_cmd_status",
    "_cmd_pause",
    "_cmd_resume",
    "_cmd_unsuspend",
    "_cmd_kill",
    "_cmd_stop",
    "_cmd_positions",
    "_acli_run",
    "_cmd_tui",
    "_cmd_chat",
    "_cmd_config_show",
    "_cmd_config_set",
    "_cmd_config_get",
    "_cmd_config_unset",
    "_cmd_config_edit",
    "_cmd_onboarding",
    "_cmd_config",
    "_cmd_sessions",
    "_cmd_logs",
    "_cmd_doctor",
    "_cmd_setup",
    "_cmd_sync_ea",
    "_cmd_profile",
    "_cmd_models",
    "_cmd_providers",
    "_cmd_ask",
    "_cmd_analyze",
    "_cmd_backtest",
    "_cmd_stress_test",
    "_cmd_backup",
    "_cmd_benchmark_run",
    "_cmd_benchmark_leaderboard",
    "_cmd_benchmark_history",
    "_cmd_benchmark_tasks",
    "_cmd_benchmark_models",
    "_cmd_benchmark",
]
