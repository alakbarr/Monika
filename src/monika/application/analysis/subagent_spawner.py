"""
Dynamic Subagent Spawner Pool (Autonomous High-Concurrency Architecture).

Orchestrates ad-hoc, task-specific child subagents with:
- Isolated context sandboxes (zero context pollution from parent or sibling workers)
- Specialized, domain-filtered toolsets
- Strict execution timeouts (asyncio.wait_for)
- Distillation token contract enforcement
- Dynamic query decomposition into targeted research specialists
"""

import asyncio
import json
import logging
import time
from dataclasses import dataclass, field, replace
from typing import Any, Callable, Dict, List, Optional, Set

from monika.core.config.role_profiles import (
    ROLE_CAPABILITY_PROFILES,
    get_role_capability_profile,
    resolve_canonical_task_role,
)
from monika.core.security.tool_classification import FILE_WRITE_TOOLS, is_broker_write_tool
from monika.domain.ports.runtime_ports import (
    compile_system_prompt_for_capacity,
    estimate_tokens,
    get_cache_breakpoint_manager,
    get_llm_client_for_task as get_client_for_task,
    PromptCapacityTier,
    resolve_prompt_capacity_tier,
    truncate_to_budget,
)

logger = logging.getLogger("TradingAgent.SubagentSpawner")


from monika.application.analysis.subagent.spawner_general import build_general_subagent_specs
from monika.application.analysis.subagent.spawner_models import (
    SubagentResult,
    SubagentSpec,
    _extract_tool_name,
)
from monika.application.analysis.subagent.spawner_research import build_trading_research_specs
from monika.application.analysis.subagent.spawner_worker import SubagentWorker


class DynamicSubagentPool:
    """
    Dynamic Subagent Pool.
    Manages pool lifecycle, parallel execution, semaphore throttling,
    and intelligent query decomposition.
    """

    def __init__(
        self,
        settings: Optional[dict] = None,
        max_concurrency: int = 4,
        default_timeout: float = 360.0,
        max_spawn_depth: int = 3,
        max_cost_usd: Optional[float] = None,
        coordinator: Optional[Any] = None,
    ):
        from monika.application.agent.harness.subagent_coordinator import SubagentCoordinator

        self.settings = settings or {}
        self.max_concurrency = max_concurrency
        self.default_timeout = default_timeout
        self.max_spawn_depth = max_spawn_depth
        self.max_cost_usd = max_cost_usd
        self.coordinator = coordinator or SubagentCoordinator(
            max_concurrent_llm_calls=max_concurrency,
            max_depth=max_spawn_depth,
        )
        self._total_cost_usd: float = 0.0
        self._semaphore = asyncio.Semaphore(max_concurrency)
        self._depth_semaphores: Dict[int, asyncio.Semaphore] = {}

    def _get_depth_semaphore(self, depth: int) -> asyncio.Semaphore:
        sem = self._depth_semaphores.get(depth)
        if sem is None:
            sem = asyncio.Semaphore(self.max_concurrency)
            self._depth_semaphores[depth] = sem
        return sem

    async def spawn_worker(
        self,
        spec: SubagentSpec,
        client: Optional[Any] = None,
        progress_callback: Optional[Callable[[str], Any]] = None,
    ) -> SubagentResult:
        """Runs a single worker via SubagentCoordinator throttling, depth control, and USD ceiling."""
        from monika.application.analysis.subagent.isolated_harness import _subagent_depth

        effective_depth = max(int(spec.spawn_depth or 0), _subagent_depth.get())
        effective_max_depth = min(
            int(self.max_spawn_depth),
            int(
                getattr(spec.coordinator or self.coordinator, "max_depth", self.max_spawn_depth) or self.max_spawn_depth
            ),
        )

        if self.max_cost_usd is not None and self.max_cost_usd > 0 and self._total_cost_usd >= self.max_cost_usd:
            return SubagentResult(
                worker_id=spec.worker_id,
                role=spec.role,
                success=False,
                content="",
                error=f"Subagent pool cost ceiling reached (${self._total_cost_usd:.4f} >= ${self.max_cost_usd:.4f})",
            )

        if effective_depth >= effective_max_depth:
            logger.warning(
                f"[SubagentPool] Blocked worker {spec.worker_id} ({spec.role}): "
                f"spawn depth {effective_depth} >= max_spawn_depth {effective_max_depth}"
            )
            return SubagentResult(
                worker_id=spec.worker_id,
                role=spec.role,
                success=False,
                content="",
                error=f"Max spawn depth {effective_max_depth} exceeded (depth={effective_depth})",
            )

        if not spec.can_spawn and effective_depth > 0:
            logger.warning(
                f"[SubagentPool] Blocked worker {spec.worker_id} ({spec.role}): leaf role restriction (can_spawn=False)"
            )
            return SubagentResult(
                worker_id=spec.worker_id,
                role=spec.role,
                success=False,
                content="",
                error="Role is restricted from spawning further subagents",
            )

        active_coord = spec.coordinator or self.coordinator
        effective_spec = replace(
            spec,
            spawn_depth=effective_depth,
            coordinator=active_coord,
            allow_broker_write=False,
        )

        sem = self._get_depth_semaphore(effective_depth)
        async with sem:
            if progress_callback:
                try:
                    cb = progress_callback(f"[PROSES] Subagent aktif: {effective_spec.role}...")
                    if asyncio.iscoroutine(cb):
                        await cb
                except Exception as exc:
                    logger.debug("Subagent start progress callback skipped: %s", exc)

            worker = SubagentWorker(spec=effective_spec, client=client, settings=self.settings)
            res = await active_coord.wait_subagent(worker.run()) if active_coord is not None else await worker.run()
            self._total_cost_usd += float(getattr(res, "cost_usd", 0.0) or 0.0)

            if progress_callback:
                status_icon = "[OK]" if res.success else "[PERINGATAN]"
                try:
                    cb = progress_callback(f"{status_icon} Subagent selesai: {effective_spec.role}")
                    if asyncio.iscoroutine(cb):
                        await cb
                except Exception as exc:
                    logger.debug("Subagent completion progress callback skipped: %s", exc)

            return res

    async def run_parallel(
        self,
        specs: List[SubagentSpec],
        client: Optional[Any] = None,
        progress_callback: Optional[Callable[[str], Any]] = None,
    ) -> List[SubagentResult]:
        """
        Executes a roster of SubagentWorkers in parallel with semaphore concurrency guarding.
        """
        if not specs:
            return []

        logger.info(f"DynamicSubagentPool: Launching {len(specs)} workers (max concurrency: {self.max_concurrency})...")

        tasks = [self.spawn_worker(spec, client=client, progress_callback=progress_callback) for spec in specs]
        results = await asyncio.gather(*tasks, return_exceptions=False)
        return list(results)

    def decompose_research_query(
        self,
        query: str,
        base_system_prompt: str = "",
        available_tools: Optional[List[Dict[str, Any]]] = None,
        tool_executor: Optional[Any] = None,
        *,
        domain_profile: str = "trading",
        research_profile: str = "macro",
    ) -> List[SubagentSpec]:
        """
        Dynamically analyzes user research query and decomposes it into a tailored roster
        of specialist subagents with specialized prompts and domain-isolated toolsets.
        """
        norm_domain = (domain_profile or "trading").strip().lower()
        is_agentic = bool(self.settings.get("analysis", {}).get("agentic", {}).get("enabled", True))

        tools_by_name: Dict[str, Dict[str, Any]] = {}
        for t in available_tools or []:
            if not isinstance(t, dict):
                continue
            t_name = _extract_tool_name(t)
            if t_name:
                tools_by_name[t_name] = t

        general_specs = build_general_subagent_specs(
            self,
            query=query,
            base_system_prompt=base_system_prompt,
            tools_by_name=tools_by_name,
            tool_executor=tool_executor,
            norm_domain=norm_domain,
            is_agentic=is_agentic,
        )
        if general_specs is not None:
            return general_specs
        return build_trading_research_specs(
            self,
            query=query,
            base_system_prompt=base_system_prompt,
            tools_by_name=tools_by_name,
            tool_executor=tool_executor,
            is_agentic=is_agentic,
            research_profile=research_profile,
        )
