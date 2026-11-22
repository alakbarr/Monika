# ==============================================================================
# File: interfaces/cli/tui_app/controllers/plugins_benchmark.py
# Description: Plugins registry & benchmark leaderboard controller for TUI
# ==============================================================================

from __future__ import annotations

import asyncio
import logging
from typing import Any

import aiohttp
from rich.text import Text
from textual.widgets import DataTable, TabbedContent

from monika.interfaces.cli.formatters import rich_escape_brackets

logger = logging.getLogger("TradingAgent.TUI")


class TuiPluginsBenchmarkController:
    """Manages Plugins and Benchmark tables cleanly without mixin state."""

    def __init__(self, app: Any) -> None:
        self.app = app

    async def refresh_benchmark_table(self) -> None:
        try:
            bench_table = self.app.query_one("#benchmark_table", DataTable)
            if self.app.standalone:
                await self._refresh_benchmark_from_db(bench_table)
                return

            headers = {"X-API-Key": self.app.api_key} if getattr(self.app, "api_key", None) else {}
            timeout = aiohttp.ClientTimeout(total=3.0)
            async with aiohttp.ClientSession(headers=headers, timeout=timeout) as session:
                async with session.get(f"{self.app.api_url}/api/v1/benchmark/leaderboard") as resp:
                    if resp.status == 200:
                        data = await resp.json()
                        leaders = data.get("leaderboard", [])
                        bench_snap = tuple(
                            (
                                item.get("model_name"),
                                item.get("avg_score"),
                                item.get("pass_rate_pct"),
                                item.get("avg_latency_s"),
                                item.get("avg_cost_usd"),
                                item.get("total_tasks"),
                            )
                            for item in leaders
                        )
                        if (
                            getattr(self.app, "_last_benchmark_snapshot", None) == bench_snap
                            and bench_table.row_count > 0
                        ):
                            return
                        self.app._last_benchmark_snapshot = bench_snap
                        bench_table.clear()
                        for idx, item in enumerate(leaders, 1):
                            bench_table.add_row(
                                f"#{idx}",
                                str(item.get("model_name", "N/A")),
                                Text(f"{(item.get('avg_score', 0) or 0) * 100:.1f}%", justify="right"),
                                Text(f"{item.get('pass_rate_pct', 0) or 0:.1f}%", justify="right"),
                                Text(f"{item.get('avg_latency_s', 0) or 0:.2f}s", justify="right"),
                                Text(f"${item.get('avg_cost_usd', 0) or 0:.4f}", justify="right"),
                                Text(str(item.get("total_tasks", 0) or 0), justify="right"),
                            )
        except Exception as ex:
            logger.debug("Error refreshing benchmark table in TUI: %s", ex)

    async def _refresh_benchmark_from_db(self, bench_table: DataTable) -> None:
        from monika.application.services.cli_runtime_service import CliRuntimeService

        bench_res = await CliRuntimeService.get_latest_benchmark_results()
        rows = bench_res.get("results") or []
        if not rows:
            return
        stats: dict[str, dict[str, Any]] = {}
        for r in rows:
            m = r["model_name"]
            if m not in stats:
                stats[m] = {"tasks": 0, "passed": 0, "score": 0.0, "cost": 0.0, "lat": 0.0}
            st = stats[m]
            st["tasks"] += 1
            st["cost"] += r.get("cost_usd") or 0.0
            st["lat"] += r.get("latency_s") or 0.0
            if not r.get("error") and r.get("overall_score"):
                st["score"] += r["overall_score"]
                if r["overall_score"] >= 0.70:
                    st["passed"] += 1
        sorted_stats = sorted(stats.items(), key=lambda x: x[1]["score"] / max(x[1]["tasks"], 1), reverse=True)
        bench_snap = tuple(
            (
                m,
                st["score"] / max(st["tasks"], 1),
                st["passed"] / max(st["tasks"], 1),
                st["lat"] / max(st["tasks"], 1),
                st["cost"] / max(st["tasks"], 1),
                st["tasks"],
            )
            for m, st in sorted_stats
        )
        if getattr(self.app, "_last_benchmark_snapshot", None) == bench_snap and bench_table.row_count > 0:
            return
        self.app._last_benchmark_snapshot = bench_snap
        bench_table.clear()
        for idx, (m, st) in enumerate(sorted_stats, 1):
            cnt = max(st["tasks"], 1)
            bench_table.add_row(
                f"#{idx}",
                m,
                Text(f"{(st['score'] / cnt) * 100:.1f}%", justify="right"),
                Text(f"{(st['passed'] / cnt) * 100:.1f}%", justify="right"),
                Text(f"{st['lat'] / cnt:.2f}s", justify="right"),
                Text(f"${st['cost'] / cnt:.4f}", justify="right"),
                Text(str(st["tasks"]), justify="right"),
            )

    async def refresh_plugins_table(self, force: bool = False) -> None:
        try:
            cached = getattr(self.app, "_cached_plugins_status", None)
            if not force and cached is not None:
                plugins = cached
            else:
                from monika.application.plugins.engine.installer import list_all_plugins_status

                plugins = await asyncio.to_thread(list_all_plugins_status)
                self.app._cached_plugins_status = plugins

            plug_snap = tuple((p["id"], p["name"], p["enabled"], p["status"], p["version"]) for p in plugins)
            table = self.app.query_one("#plugins_table", DataTable)
            if getattr(self.app, "_last_plugins_snapshot", None) == plug_snap and table.row_count > 0:
                return
            self.app._last_plugins_snapshot = plug_snap

            table.clear()
            for p in plugins:
                status_styled = (
                    "[bold green]ACTIVE[/]"
                    if p["enabled"]
                    else ("[bold yellow]DEGRADED[/]" if p["status"].startswith("DEGRADED") else "[dim]DISABLED[/]")
                )
                desc_raw = p.get("description", "")
                desc_short = rich_escape_brackets(desc_raw[:45] + ("..." if len(desc_raw) > 45 else ""))
                table.add_row(
                    p["id"],
                    rich_escape_brackets(str(p.get("name", ""))),
                    p["category"],
                    p["version"],
                    p["origin"],
                    status_styled,
                    desc_short,
                    key=p["id"],
                )
        except Exception as ex:
            logger.debug("Error refreshing plugins table in TUI: %s", ex)

    async def action_toggle_plugin(self) -> None:
        if self.app._is_input_focused():
            return
        try:
            tabs = self.app.query_one("#main_tabs", TabbedContent)
            if tabs.active != "tab_plugins":
                tabs.active = "tab_plugins"
                await self.refresh_plugins_table()
                return
            table = self.app.query_one("#plugins_table", DataTable)
            if table.cursor_row is None:
                return
            row_key = table.coordinate_to_cell_key(table.cursor_coordinate).row_key
            if not row_key or not row_key.value:
                return
            plugin_id = str(row_key.value)
            from monika.application.plugins.engine.installer import list_all_plugins_status, toggle_plugin_state

            plugins = {p["id"]: p for p in await asyncio.to_thread(list_all_plugins_status)}
            if plugin_id in plugins:
                p = plugins[plugin_id]
                if not p["can_toggle"]:
                    self.app.notify(f"Plugin '{plugin_id}' is a core non-bypassable invariant.", severity="warning")
                    return
                ok, msg = await asyncio.to_thread(toggle_plugin_state, plugin_id, p["category"], not p["enabled"])
                self.app._cached_plugins_status = None
                if ok:
                    self.app.notify(msg, severity="information")
                    await self.refresh_plugins_table(force=True)
                else:
                    self.app.notify(msg, severity="error")
        except Exception as ex:
            logger.error("Error in action_toggle_plugin: %s", ex)

    def action_install_plugin(self) -> None:
        if self.app._is_input_focused():
            return
        from monika.interfaces.cli.overlays.plugin_install_modal import PluginInstallModalScreen

        self.app.push_screen(PluginInstallModalScreen(), self._on_plugin_install_modal_closed)

    async def _on_plugin_install_modal_closed(self, result: Any) -> None:
        self.app._cached_plugins_status = None
        await self.refresh_plugins_table(force=True)
