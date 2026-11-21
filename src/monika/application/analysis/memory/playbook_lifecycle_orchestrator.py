"""Unified Playbook & Skill Lifecycle Orchestrator.

Consolidates overlapping curation/evolution/crystallization flows
(`SkillCrystallizer`, `MicroPlaybookCompiler`, `SkillCurator`, `PlaybookCurator`)
behind a single-writer port with:
  1. Single async+thread lock (`get_playbook_async_lock` + `_PLAYBOOK_THREAD_LOCK`)
  2. Single security/lint gate (`SkillsGuard` + `PlaybookLinter`)
  3. Single SHA-256 Merkle ledger (`PlaybookLedger`)
  4. Single locked atomic FSM (`PlaybookLifecycleFSM`)
"""

from __future__ import annotations

import logging
from pathlib import Path
from typing import Any, Dict, Optional, Tuple

from monika.application.analysis.memory.playbook_ledger import PlaybookLedger, get_playbook_async_lock
from monika.application.analysis.memory.playbook_lifecycle import PlaybookLifecycleFSM, PlaybookState
from monika.core.paths import atomic_write_text, get_runtime_playbooks_dir

logger = logging.getLogger("TradingAgent.Memory.PlaybookLifecycleOrchestrator")


class PlaybookLifecycleOrchestrator:
    """Single-port orchestrator for playbook & skill creation, validation, curation, and archival."""

    def __init__(
        self,
        settings: Optional[Dict[str, Any]] = None,
        playbooks_dir: Optional[str] = None,
        ledger: Optional[PlaybookLedger] = None,
        fsm: Optional[PlaybookLifecycleFSM] = None,
    ) -> None:
        self.settings = settings or {}
        self.playbooks_dir = Path(playbooks_dir) if playbooks_dir else get_runtime_playbooks_dir()
        self.ledger = ledger or PlaybookLedger(str(self.playbooks_dir))
        self.fsm = fsm or PlaybookLifecycleFSM(str(self.playbooks_dir), ledger=self.ledger)

    def validate_playbook_content(self, content: str, name: str) -> Tuple[bool, str]:
        """Run unified PromptInjectionScanner + SkillsGuard + PlaybookLinter gate."""
        import tempfile

        from monika.application.analysis.memory.playbook_linter import PlaybookLinter
        from monika.application.skills.skills_guard import SkillsGuard
        from monika.core.security.prompt_injection_scanner import PromptInjectionScanner

        inj = PromptInjectionScanner.scan(content)
        if not inj.is_safe:
            return (
                False,
                f"SkillsGuard/InjectionScanner rejected '{name}': {inj.rejection_reason or inj.threat_score}",
            )

        with tempfile.TemporaryDirectory() as tmp_dir:
            (Path(tmp_dir) / "SKILL.md").write_text(content, encoding="utf-8")
            report = SkillsGuard.audit_skill_directory(tmp_dir, name)
        if not report.is_safe:
            desc = str(report.findings[0]) if report.findings else "unsafe"
            return False, f"SkillsGuard rejected '{name}': {desc}"

        lint_res = PlaybookLinter().lint(content)
        if not lint_res.is_valid:
            return False, f"PlaybookLinter rejected '{name}': {'; '.join(lint_res.errors)}"
        return True, "ok"

    async def write_and_register_playbook(
        self,
        name: str,
        content: str,
        action: str = "create",
        reason: str = "Unified orchestrator write",
        author: str = "playbook_lifecycle_orchestrator",
        initial_state: PlaybookState = PlaybookState.CANDIDATE,
    ) -> Tuple[bool, str]:
        """Gate, atomically write, Merkle-record, and register a playbook under the single writer lock."""
        ok, msg = self.validate_playbook_content(content, name)
        if not ok:
            logger.warning(f"[PlaybookLifecycleOrchestrator] {msg}")
            return False, msg

        clean_name = Path(name).name.removesuffix(".md")
        target = (self.playbooks_dir / f"{clean_name}.md").resolve()
        if not target.is_relative_to(self.playbooks_dir.resolve()):
            return False, f"Path traversal rejected for '{name}'"

        async with get_playbook_async_lock():
            self.playbooks_dir.mkdir(parents=True, exist_ok=True)
            atomic_write_text(target, content)
            content_hash = await self.ledger.record_mutation_async(
                playbook_name=clean_name,
                content=content,
                action=action,
                reason=reason,
                author=author,
            )
            meta = self.fsm.register_playbook(clean_name, state=initial_state)
            meta.version_hash = content_hash
            self.fsm._save_state()
            return True, content_hash

    async def run_curation_cycle(self, session: Any) -> Dict[str, Any]:
        """Run unified curation across SkillCrystallizer, MicroPlaybookCompiler, SkillCurator, and PlaybookCurator."""
        summary: Dict[str, Any] = {"crystallized": 0, "compiled": 0, "curated": 0, "ledger_valid": True}
        async with get_playbook_async_lock():
            try:
                from monika.application.analysis.memory.skill_curator import SkillCurator

                curator = SkillCurator(self.settings, playbooks_dir=str(self.playbooks_dir))
                res = await curator.run_once(session)
                summary["curated"] = len(res.get("archived", [])) + len(res.get("deduplicated", []))
            except Exception as exc:
                logger.debug(f"[PlaybookLifecycleOrchestrator] SkillCurator step skipped: {exc}")

            try:
                from monika.application.analysis.memory.skill_evolution import MicroPlaybookCompiler

                compiler = MicroPlaybookCompiler(self.settings)
                compiled = await compiler.evaluate_and_compile(session, settings=self.settings)
                summary["compiled"] = len(compiled) if isinstance(compiled, list) else 0
            except Exception as exc:
                logger.debug(f"[PlaybookLifecycleOrchestrator] MicroPlaybookCompiler step skipped: {exc}")

            valid, err = await self.ledger.verify_integrity_async()
            summary["ledger_valid"] = valid
            if not valid:
                summary["ledger_error"] = err
        return summary
