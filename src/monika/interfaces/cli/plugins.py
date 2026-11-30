# ==============================================================================
# File: cli/plugins.py
# ==============================================================================

"""
CLI Plugin Management for Monika.
Handles 'monika plugin list', 'monika plugin install', 'monika plugin uninstall',
and 'monika plugin info' commands.
"""

import logging
import subprocess
import sys
from typing import Any, Dict, List, Optional

from rich.console import Console
from rich.panel import Panel
from rich.table import Table

from monika.application.plugins.engine.contract import PluginCategory, PluginOrigin
from monika.application.plugins.engine.engine import PluginEngine
from monika.core.config.settings import load_all_config
from monika.interfaces.cli.theme import (
    BRASS,
    LEDGER_BOX,
    PAPER,
    PHOSPHOR_AMBER,
    get_console,
    stamp_err,
    stamp_ok,
    stamp_warn,
)

logger = logging.getLogger("TradingAgent.CLI.Plugins")
console = get_console()


def handle_plugin_command(args) -> int:
    """Entrypoint dispatcher for `monika plugin ...` subcommands."""
    subaction = getattr(args, "plugin_action", "list")
    if subaction == "list":
        return cmd_plugin_list(args)
    elif subaction == "install":
        return cmd_plugin_install(args)
    elif subaction == "uninstall":
        return cmd_plugin_uninstall(args)
    elif subaction == "info":
        return cmd_plugin_info(args)
    elif subaction == "enable":
        return cmd_plugin_enable(args)
    elif subaction == "disable":
        return cmd_plugin_disable(args)
    else:
        console.print(f"[red]Unknown plugin action: {subaction}[/red]")
        return 1


def _mask_plugin_config(obj: Any) -> Any:
    """Recursively mask sensitive keys in plugin configuration before terminal output."""
    if isinstance(obj, dict):
        masked: dict[str, Any] = {}
        for k, v in obj.items():
            kl = str(k).lower()
            if any(tok in kl for tok in ("key", "secret", "token", "password", "passphrase", "webhook", "url")):
                masked[k] = "********" if v else ""
            else:
                masked[k] = _mask_plugin_config(v)
        return masked
    if isinstance(obj, list):
        return [_mask_plugin_config(i) for i in obj]
    return obj


def _create_engine(settings: Optional[dict] = None) -> PluginEngine:
    from monika.core.paths import get_repo_root

    cfg = settings or load_all_config()
    engine = PluginEngine()
    # Discover installed plugins without starting full runtime loops
    for ep_plugin in engine.discover_entrypoints():
        engine.register_plugin_instance(ep_plugin)

    plugins_cfg = cfg.get("plugins", {})
    auto_dirs = plugins_cfg.get("directories", ["plugins", "custom_plugins"])
    repo_root = str(get_repo_root())
    import os

    builtin_dir = os.path.join(repo_root, "src", "monika", "application", "plugins")
    candidate_dirs = [builtin_dir, *[d if os.path.isabs(d) else os.path.join(repo_root, d) for d in auto_dirs]]
    seen_dirs: set[str] = set()
    for abs_d in candidate_dirs:
        norm_d = os.path.normcase(os.path.abspath(abs_d))
        if norm_d in seen_dirs:
            continue
        seen_dirs.add(norm_d)
        for dir_plugin in engine.discover_directory_plugins(abs_d):
            engine.register_plugin_instance(dir_plugin)

    engine.apply_settings_overrides(cfg)
    return engine


def cmd_plugin_list(args) -> int:
    """List all detected plugins with status and metadata."""
    settings = load_all_config()
    engine = _create_engine(settings)

    table = Table(
        title=f"[{PHOSPHOR_AMBER}]Monika Installed & Builtin Plugins[/]",
        box=LEDGER_BOX,
        header_style=f"bold {PHOSPHOR_AMBER}",
    )
    table.add_column("Plugin ID", style=f"bold {BRASS}")
    table.add_column("Name", style=PAPER)
    table.add_column("Category", style=f"bold {PHOSPHOR_AMBER}")
    table.add_column("Version", style=PAPER)
    table.add_column("Origin", style=PAPER)
    table.add_column("Status", justify="center")
    table.add_column("Description", style="dim")

    for pid, plugin in sorted(engine.plugins.items()):
        meta = plugin.metadata
        engine.check_required_packages(plugin)

        if not plugin.is_enabled:
            status_str = stamp_err("DISABLED")
        elif plugin.status == "DEGRADED_MISSING_DEPENDENCIES":
            status_str = stamp_warn("DEGRADED")
        else:
            status_str = stamp_ok("ACTIVE")

        cat_str = meta.category.value if hasattr(meta.category, "value") else str(meta.category)
        origin_str = meta.origin.value if hasattr(meta.origin, "value") else str(meta.origin)

        table.add_row(
            meta.id,
            meta.name,
            cat_str,
            meta.version,
            origin_str,
            status_str,
            (meta.description or "")[:45] + ("..." if len(meta.description or "") > 45 else ""),
        )

    console.print(table)
    console.print("\n[dim]To inspect a plugin: `python -m monika.interfaces.cli.main plugin info <plugin_id>`[/dim]")
    return 0


def cmd_plugin_install(args) -> int:
    """Install a plugin package via pip (validated against security kill list) and verify entry points."""
    from rich.markup import escape

    from monika.application.plugins.engine.installer import run_pip_install, validate_package_spec

    target = getattr(args, "package_name", None)
    if not target:
        console.print("[red]Error: Package name required. Usage: monika plugin install <name>[/red]")
        return 1

    package_name = (
        target
        if target.startswith("monika-plugin-") or "/" in target or "\\" in target or target.endswith(".whl")
        else f"monika-plugin-{target}"
    )

    is_valid, err_msg = validate_package_spec(package_name)
    if not is_valid:
        console.print(f"[bold red]Security validation failed: {escape(err_msg)}[/]")
        return 1

    if not getattr(args, "yes", False):
        if sys.stdin and hasattr(sys.stdin, "isatty") and sys.stdin.isatty():
            from rich.prompt import Confirm

            if not Confirm.ask(
                f"Install plugin package '{escape(package_name)}' via pip (executes package build hooks)?",
                default=False,
            ):
                console.print("[yellow]Plugin installation aborted by operator.[/]")
                return 1
        else:
            console.print("[red]Non-interactive plugin install requires '-y' / '--yes'.[/red]")
            return 1

    console.print(f"[bold cyan]Installing Monika plugin package:[/] [bold]{escape(package_name)}[/]")
    ok, output = run_pip_install(package_name)
    if not ok:
        console.print(f"[bold red]Installation failed for {escape(package_name)}: {escape(output[:300])}[/]")
        return 1

    console.print(f"[bold green]Successfully installed {escape(package_name)}![/]")
    console.print("\n[cyan]Verifying discovered entry points...[/]")

    engine = _create_engine()
    matching = [p for p in engine.plugins.values() if p.metadata.origin == PluginOrigin.PIP_PACKAGE]
    if matching:
        console.print(f"[green]Discovered {len(matching)} pip plugin(s):[/]")
        for p in matching:
            console.print(
                f"  - [bold]{escape(p.metadata.id)}[/] ({escape(p.metadata.name)} v{escape(p.metadata.version)})"
            )
    else:
        console.print(
            "[yellow]Note: No 'monika.plugins' entry_points found in package. Ensure package implements entry points.[/]"
        )

    console.print("\n[dim]Configure plugin options in `settings.yaml:plugins` to activate.[/dim]")
    return 0


def cmd_plugin_uninstall(args) -> int:
    """Uninstall a plugin package via pip."""
    from rich.markup import escape

    from monika.application.plugins.engine.installer import run_pip_uninstall

    target = getattr(args, "package_name", None)
    if not target:
        console.print("[red]Error: Package name required. Usage: monika plugin uninstall <name>[/red]")
        return 1

    package_name = target if target.startswith("monika-plugin-") else f"monika-plugin-{target}"
    if not getattr(args, "yes", False):
        if sys.stdin and hasattr(sys.stdin, "isatty") and sys.stdin.isatty():
            from rich.prompt import Confirm

            if not Confirm.ask(f"Uninstall plugin package '{escape(package_name)}'?", default=False):
                console.print("[yellow]Plugin uninstall aborted by operator.[/]")
                return 1
        else:
            console.print("[red]Non-interactive plugin uninstall requires '-y' / '--yes'.[/red]")
            return 1

    console.print(f"[bold yellow]Uninstalling plugin package:[/] [bold]{escape(package_name)}[/]")
    ok, output = run_pip_uninstall(package_name)
    if ok:
        console.print(f"[bold green]Successfully uninstalled {escape(package_name)}![/]")
        return 0
    console.print(f"[bold red]Failed to uninstall {escape(package_name)}: {escape(output[:300])}[/]")
    return 1


def cmd_plugin_info(args) -> int:
    """Show detailed metadata and configuration schema for a specific plugin."""
    from rich.markup import escape

    target_id = getattr(args, "package_name", None)
    if not target_id:
        console.print("[red]Error: Plugin ID required. Usage: monika plugin info <plugin_id>[/red]")
        return 1

    engine = _create_engine()
    plugin = engine.get_plugin(target_id)
    if not plugin:
        console.print(f"[red]Plugin '{escape(target_id)}' not found in active registries.[/red]")
        return 1

    meta = plugin.metadata
    masked_cfg = _mask_plugin_config(plugin.config)
    info_text = f"""[bold cyan]Plugin ID:[/] {escape(str(meta.id))}
[bold cyan]Name:[/] {escape(str(meta.name))} (v{escape(str(meta.version))})
[bold cyan]Category:[/] {escape(str(meta.category.value if hasattr(meta.category, "value") else meta.category))}
[bold cyan]Origin:[/] {escape(str(meta.origin.value if hasattr(meta.origin, "value") else meta.origin))}
[bold cyan]Author:[/] {escape(str(meta.author or "Unknown"))}
[bold cyan]Is Core:[/] {meta.is_core}
[bold cyan]Status:[/] {escape(str(plugin.status))}
[bold cyan]Description:[/] {escape(str(meta.description or "No description provided."))}
[bold cyan]Dependencies:[/] {escape(", ".join(meta.dependencies) if meta.dependencies else "None")}
[bold cyan]Required Packages:[/] {escape(", ".join(meta.required_packages) if meta.required_packages else "None")}
[bold cyan]Current Config:[/] {escape(str(masked_cfg))}
"""
    console.print(Panel(info_text.strip(), title=f"Plugin Info: {escape(str(meta.id))}", border_style="cyan"))
    return 0


def cmd_plugin_enable(args) -> int:
    """Enable a plugin by ID."""
    from rich.markup import escape

    plugin_id = getattr(args, "plugin_name", None) or getattr(args, "target", None)
    if not plugin_id:
        console.print("[red]Error: Plugin ID is required to enable (e.g. monika plugin enable discord_alert)[/red]")
        return 1

    from monika.application.plugins.engine.installer import list_all_plugins_status, toggle_plugin_state

    plugins = list_all_plugins_status()
    target = next((p for p in plugins if p["id"] == plugin_id), None)
    if target is None:
        console.print(f"[bold red]Plugin '{escape(plugin_id)}' not found in registered plugins.[/]")
        return 1
    category = target["category"]

    ok, msg = toggle_plugin_state(plugin_id, category, True)
    if ok:
        console.print(f"[bold green]Successfully enabled plugin '{escape(plugin_id)}'[/]")
        return 0
    else:
        console.print(f"[bold red]Failed to enable plugin '{escape(plugin_id)}': {escape(msg)}[/]")
        return 1


def cmd_plugin_disable(args) -> int:
    """Disable a plugin by ID."""
    from rich.markup import escape

    plugin_id = getattr(args, "plugin_name", None) or getattr(args, "target", None)
    if not plugin_id:
        console.print("[red]Error: Plugin ID is required to disable (e.g. monika plugin disable discord_alert)[/red]")
        return 1

    from monika.application.plugins.engine.installer import list_all_plugins_status, toggle_plugin_state

    plugins = list_all_plugins_status()
    target = next((p for p in plugins if p["id"] == plugin_id), None)
    if target is None:
        console.print(f"[bold red]Plugin '{escape(plugin_id)}' not found in registered plugins.[/]")
        return 1
    category = target["category"]

    ok, msg = toggle_plugin_state(plugin_id, category, False)
    if ok:
        console.print(f"[bold yellow]Successfully disabled plugin '{escape(plugin_id)}'[/]")
        return 0
    else:
        console.print(f"[bold red]Failed to disable plugin '{escape(plugin_id)}': {escape(msg)}[/]")
        return 1
