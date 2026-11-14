"""
Recursive Harness Service for Monika.

Unified facade orchestrating:
1. Task-Level Recursion: Propose -> Probe -> Contrastive Select -> Compose.
2. Harnessing-Level Recursion: Reflect & Record Domain Experience into Persistent Library.
"""

from __future__ import annotations

import asyncio
import logging
import uuid
from dataclasses import dataclass
from pathlib import Path
from typing import Any, Mapping, Optional

from monika.application.analysis.recursive_harness.composer import CompositionResult, HarnessComposer
from monika.application.analysis.recursive_harness.library import DomainExperienceLibrary
from monika.application.analysis.recursive_harness.prober import HarnessProber, ScenarioBasedProbeRunner
from monika.application.analysis.recursive_harness.proposer import HarnessProposer
from monika.application.analysis.recursive_harness.selector import ContrastiveSelection, ContrastiveSelector
from monika.application.analysis.recursive_harness.surface import MONIKA_SURFACE
from monika.application.analysis.recursive_harness.tree import HarnessTree
from monika.core.container import ServiceContainer, get_container
from monika.domain.harness.models import SurfaceSpec

logger = logging.getLogger("TradingAgent.RecursiveHarnessService")


@dataclass(frozen=True)
class RecursionCycleResult:
    """The complete result of an autonomous recursive harnessing cycle."""

    run_id: str
    domain: str
    final_tree: HarnessTree
    selection: ContrastiveSelection
    composition: CompositionResult
    experience_recorded: bool
    summary: str


class RecursiveHarnessService:
    """Main entry point for recursive agent self-improvement in Monika."""

    def __init__(
        self,
        library: Optional[DomainExperienceLibrary] = None,
        proposer: Optional[HarnessProposer] = None,
        prober: Optional[HarnessProber] = None,
        selector: Optional[ContrastiveSelector] = None,
        composer: Optional[HarnessComposer] = None,
        spec: SurfaceSpec = MONIKA_SURFACE,
        settings: Optional[Mapping[str, Any]] = None,
    ):
        self.spec = spec
        self.settings = dict(settings) if settings else {}
        self.library = library or DomainExperienceLibrary(spec=spec)
        self.proposer = proposer or HarnessProposer(spec=spec)
        self.prober = prober or HarnessProber(custom_runner=ScenarioBasedProbeRunner(settings=self.settings))
        self.selector = selector or ContrastiveSelector()
        self.composer = composer or HarnessComposer(spec=spec)

    def _execute_selection_and_compose(
        self,
        *,
        domain: str,
        base: HarnessTree,
        prior_lessons: str,
        scen_data: Mapping[str, Any],
        k_candidates: int,
    ) -> tuple[ContrastiveSelection, CompositionResult]:
        candidates = self.proposer.propose_candidates(
            base_tree=base,
            domain=domain,
            regime_context=scen_data,
            historical_lessons=prior_lessons,
            k_candidates=k_candidates,
        )
        probe_results = self.prober.probe_candidates(
            base_tree=base,
            candidates=candidates,
            scenario_data=scen_data,
        )
        selection = self.selector.select(
            domain=domain,
            probe_results=probe_results,
            regime_context=scen_data,
        )
        composition = self.composer.compose(base_tree=base, selection=selection)
        return selection, composition

    def run_recursion_cycle(
        self,
        domain: str,
        base_tree: Optional[HarnessTree] = None,
        scenario_data: Optional[Mapping[str, Any]] = None,
        run_id: Optional[str] = None,
        k_candidates: int = 2,
    ) -> RecursionCycleResult:
        """Executes a synchronous two-level recursive harnessing cycle for the given market domain."""
        cycle_id = run_id or f"cycle_{uuid.uuid4().hex[:10]}"
        scen_data = scenario_data or {"domain": domain, "mode": "simulation"}

        if base_tree is None:
            latest = self.library.get_latest_harness(domain)
            base = latest if latest is not None else HarnessTree.build_baseline_tree(spec=self.spec)
        else:
            base = base_tree

        prior_lessons = self.library.format_domain_lessons_for_prompt(domain, max_lessons=3)
        selection, composition = self._execute_selection_and_compose(
            domain=domain,
            base=base,
            prior_lessons=prior_lessons,
            scen_data=scen_data,
            k_candidates=k_candidates,
        )

        exp_recorded = False
        if composition.was_modified:
            self.library.record_experience(
                domain=domain,
                run_id=cycle_id,
                tree=composition.final_tree,
                cue=selection.experience_cue,
                lesson=selection.experience_lesson,
                evidence=selection.evidence,
            )
            exp_recorded = True

        summary = (
            f"Recursive cycle [{cycle_id}] for domain '{domain}': "
            f"Chosen: '{selection.chosen_candidate_id}' (base={selection.chosen_is_base}). "
            f"Score: {selection.composite_score:.3f}. Modified: {composition.was_modified}."
        )
        logger.info(f"[RecursiveHarnessService] {summary}")

        return RecursionCycleResult(
            run_id=cycle_id,
            domain=domain,
            final_tree=composition.final_tree,
            selection=selection,
            composition=composition,
            experience_recorded=exp_recorded,
            summary=summary,
        )

    async def run_recursion_cycle_async(
        self,
        domain: str,
        base_tree: Optional[HarnessTree] = None,
        scenario_data: Optional[Mapping[str, Any]] = None,
        run_id: Optional[str] = None,
        k_candidates: int = 2,
        session: Any = None,
    ) -> RecursionCycleResult:
        """Execute a two-level recursive harnessing cycle with PostgreSQL persistence."""
        cycle_id = run_id or f"cycle_{uuid.uuid4().hex[:10]}"
        scen_data = scenario_data or {"domain": domain, "mode": "simulation"}

        if base_tree is None:
            latest = await self.library.get_latest_harness_async(domain, session=session)
            base = latest if latest is not None else HarnessTree.build_baseline_tree(spec=self.spec)
        else:
            base = base_tree

        prior_lessons = await self.library.format_domain_lessons_for_prompt_async(
            domain, max_lessons=3, session=session
        )
        selection, composition = await asyncio.to_thread(
            self._execute_selection_and_compose,
            domain=domain,
            base=base,
            prior_lessons=prior_lessons,
            scen_data=scen_data,
            k_candidates=k_candidates,
        )

        exp_recorded = False
        if composition.was_modified:
            await self.library.record_experience_async(
                domain=domain,
                run_id=cycle_id,
                tree=composition.final_tree,
                cue=selection.experience_cue,
                lesson=selection.experience_lesson,
                evidence=selection.evidence,
                session=session,
            )
            exp_recorded = True

        summary = (
            f"Recursive cycle [{cycle_id}] for domain '{domain}': "
            f"Chosen: '{selection.chosen_candidate_id}' (base={selection.chosen_is_base}). "
            f"Score: {selection.composite_score:.3f}. Modified: {composition.was_modified}."
        )
        logger.info(f"[RecursiveHarnessService] {summary}")

        return RecursionCycleResult(
            run_id=cycle_id,
            domain=domain,
            final_tree=composition.final_tree,
            selection=selection,
            composition=composition,
            experience_recorded=exp_recorded,
            summary=summary,
        )


def get_harness_service(
    *,
    container: Optional[ServiceContainer] = None,
    settings: Optional[Mapping[str, Any]] = None,
    root_dir: Optional[Path | str] = None,
    spec: SurfaceSpec = MONIKA_SURFACE,
) -> RecursiveHarnessService:
    """Resolve or register the shared RecursiveHarnessService DI singleton."""
    if root_dir is not None:
        return RecursiveHarnessService(
            library=DomainExperienceLibrary(root_dir=root_dir, spec=spec),
            prober=HarnessProber(custom_runner=ScenarioBasedProbeRunner(settings=dict(settings) if settings else None)),
            spec=spec,
            settings=settings,
        )

    target_container = container if container is not None else get_container()
    existing = target_container.get("harness_service")
    if isinstance(existing, RecursiveHarnessService):
        lib = getattr(existing, "library", None)
        if getattr(lib, "_fixed_root", None) is None and getattr(existing, "spec", spec) == spec:
            return existing

    resolved_settings = dict(settings) if settings else dict(target_container.get("settings") or {})
    svc = RecursiveHarnessService(
        library=DomainExperienceLibrary(spec=spec),
        prober=HarnessProber(custom_runner=ScenarioBasedProbeRunner(settings=resolved_settings)),
        spec=spec,
        settings=resolved_settings,
    )
    target_container.register_instance("harness_service", svc)
    return svc
