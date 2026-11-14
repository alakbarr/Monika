"""
Domain Experience Library for Monika (Harnessing-Level Recursion).

Stores structured lessons, contrastive reflections, and adopted harness snapshots
organized by market domain (Asset Class + Regime), backed by both local workspace
markdown snapshots and PostgreSQL (`harness_experience_records`).
"""

from __future__ import annotations

import json
import logging
import os
import re
from contextlib import asynccontextmanager
from dataclasses import dataclass
from datetime import datetime, timezone
from pathlib import Path
from typing import Any, AsyncIterator, Callable, Mapping, Optional

from monika.application.analysis.recursive_harness.surface import MONIKA_SURFACE
from monika.application.analysis.recursive_harness.tree import HarnessTree
from monika.core.paths import get_data_dir
from monika.domain.harness.models import SurfaceSpec

logger = logging.getLogger("TradingAgent.HarnessLibrary")


def sanitize_domain_slug(domain: str) -> str:
    """Normalizes domain identifier (e.g. 'FX / Trending' -> 'FX__TRENDING')."""
    clean = re.sub(r"\s*[/\\|]+\s*", "__", domain.strip().upper())
    clean = re.sub(r"\s+", "_", clean)
    clean = re.sub(r"[^A-Z0-9_\-]", "", clean)
    return clean or "GENERAL__BALANCED"


def _normalize_run_id(run_id: str) -> str:
    return re.sub(r"[^a-zA-Z0-9_\-]", "_", run_id.strip()) or "run_default"


def _is_real_session(session: Any) -> bool:
    if session is None:
        return False
    mod = getattr(type(session), "__module__", "")
    if mod.startswith("unittest.mock"):
        return False
    return hasattr(session, "execute") and hasattr(session, "flush")


@dataclass(frozen=True)
class DomainExperienceEntry:
    """A verified empirical lesson stored in the domain library."""

    domain: str
    run_id: str
    timestamp: str
    cue: str
    lesson: str
    evidence: Mapping[str, Any]
    harness_path: Path

    def to_markdown(self) -> str:
        evidence_json = json.dumps(self.evidence, indent=2, sort_keys=True)
        return (
            f"# Experience Record: {self.run_id}\n\n"
            f"- **Domain**: `{self.domain}`\n"
            f"- **Recorded At**: `{self.timestamp}`\n\n"
            f"## Cue (Market Trigger Pattern)\n"
            f"{self.cue.strip()}\n\n"
            f"## Lesson (Causal Mechanism & Contrast)\n"
            f"{self.lesson.strip()}\n\n"
            f"## Empirical Evidence\n"
            f"```json\n{evidence_json}\n```\n"
        )


class DomainExperienceLibrary:
    """Manages persistent storage of domain harnesses and contrastive experiences."""

    def __init__(
        self,
        root_dir: Optional[Path | str] = None,
        spec: SurfaceSpec = MONIKA_SURFACE,
        *,
        db_enabled: Optional[bool] = None,
        session_factory: Optional[Callable[[], Any]] = None,
    ):
        self._fixed_root: Optional[Path] = Path(root_dir).resolve() if root_dir is not None else None
        self.spec = spec
        self._db_enabled: bool = (root_dir is None) if db_enabled is None else bool(db_enabled)
        self._session_factory = session_factory
        self.root.mkdir(parents=True, exist_ok=True)

    @property
    def root(self) -> Path:
        """Resolve library root dynamically unless an explicit root_dir was pinned."""
        if self._fixed_root is not None:
            return self._fixed_root
        resolved = get_data_dir() / "harness_library"
        resolved.mkdir(parents=True, exist_ok=True)
        return resolved

    @root.setter
    def root(self, value: Path | str) -> None:
        resolved = Path(value).resolve()
        resolved.mkdir(parents=True, exist_ok=True)
        self._fixed_root = resolved

    def _should_auto_db(self) -> bool:
        if self._session_factory is not None:
            return True
        if not self._db_enabled:
            return False
        # Unit tests that do not supply an explicit session/session_factory remain hermetic.
        return not os.environ.get("PYTEST_CURRENT_TEST")

    @asynccontextmanager
    async def _db_session(self, *, write: bool) -> AsyncIterator[Any]:
        if self._session_factory is not None:
            async with self._session_factory() as sess:
                yield sess
                if write and hasattr(sess, "commit"):
                    await sess.commit()
            return

        from monika.infrastructure.database.db import get_read_session, get_write_session

        cm = get_write_session() if write else get_read_session()
        async with cm as sess:
            yield sess

    def _domain_dir(self, domain: str) -> Path:
        slug = sanitize_domain_slug(domain)
        d = self.root / slug
        d.mkdir(parents=True, exist_ok=True)
        return d

    def record_experience(
        self,
        domain: str,
        run_id: str,
        tree: HarnessTree,
        cue: str,
        lesson: str,
        evidence: Mapping[str, Any],
    ) -> DomainExperienceEntry:
        """Store an adopted harness snapshot and its structured experience markdown on disk."""
        d_dir = self._domain_dir(domain)
        slug = sanitize_domain_slug(domain)
        clean_run = _normalize_run_id(run_id)
        entry_dir = d_dir / "harnesses" / clean_run
        harness_dir = entry_dir / "harness"
        entry_dir.mkdir(parents=True, exist_ok=True)

        tree.export_to_directory(harness_dir)

        now_iso = datetime.now(timezone.utc).isoformat()
        entry = DomainExperienceEntry(
            domain=slug,
            run_id=clean_run,
            timestamp=now_iso,
            cue=cue,
            lesson=lesson,
            evidence=evidence,
            harness_path=harness_dir,
        )
        exp_file = entry_dir / "EXPERIENCE.md"
        exp_file.write_text(entry.to_markdown(), encoding="utf-8")

        self._update_index(slug)
        logger.info(f"[HarnessLibrary] Recorded experience for domain '{slug}' run '{clean_run}'")
        return entry

    async def record_experience_db(
        self,
        session: Any,
        *,
        domain: str,
        run_id: str,
        tree: HarnessTree,
        cue: str,
        lesson: str,
        evidence: Mapping[str, Any],
    ) -> Any:
        """Persist a harness experience record and tree snapshot into the database session."""
        if not _is_real_session(session):
            return None
        from monika.infrastructure.database.repositories.harness_experience_repository import (
            HarnessExperienceRepository,
        )

        repo = HarnessExperienceRepository(session)
        return await repo.upsert_record(
            domain_slug=sanitize_domain_slug(domain),
            run_id=_normalize_run_id(run_id),
            cue=cue,
            lesson=lesson,
            evidence=evidence,
            tree_snapshot=tree.to_dict(),
        )

    async def record_experience_async(
        self,
        domain: str,
        run_id: str,
        tree: HarnessTree,
        cue: str,
        lesson: str,
        evidence: Mapping[str, Any],
        *,
        session: Any = None,
    ) -> DomainExperienceEntry:
        """Store an adopted harness snapshot both on disk and in PostgreSQL."""
        entry = self.record_experience(
            domain=domain,
            run_id=run_id,
            tree=tree,
            cue=cue,
            lesson=lesson,
            evidence=evidence,
        )
        if _is_real_session(session):
            await self.record_experience_db(
                session,
                domain=domain,
                run_id=run_id,
                tree=tree,
                cue=cue,
                lesson=lesson,
                evidence=evidence,
            )
            return entry

        if not self._should_auto_db():
            return entry

        try:
            async with self._db_session(write=True) as db_sess:
                await self.record_experience_db(
                    db_sess,
                    domain=domain,
                    run_id=run_id,
                    tree=tree,
                    cue=cue,
                    lesson=lesson,
                    evidence=evidence,
                )
        except Exception as db_err:
            logger.debug(f"[HarnessLibrary] PostgreSQL record sync skipped (non-fatal): {db_err}")
        return entry

    def _update_index(self, domain_slug: str) -> None:
        d_dir = self.root / domain_slug
        harnesses_dir = d_dir / "harnesses"
        if not harnesses_dir.is_dir():
            return

        entries: list[str] = []
        for run_path in sorted(harnesses_dir.iterdir()):
            if run_path.is_dir() and (run_path / "EXPERIENCE.md").is_file():
                entries.append(run_path.name)

        index_file = d_dir / "INDEX.md"
        content = [
            f"# Domain Experience Index: {domain_slug}\n",
            f"Total adopted harness iterations: {len(entries)}\n",
            "## Adopted Runs\n",
        ]
        for e in entries:
            content.append(f"- [{e}](harnesses/{e}/EXPERIENCE.md)")
        index_file.write_text("\n".join(content) + "\n", encoding="utf-8")

    def list_domains(self) -> list[str]:
        """Lists all registered domain directories."""
        return sorted(p.name for p in self.root.iterdir() if p.is_dir())

    async def list_domains_db(self, session: Any) -> list[str]:
        """List all persisted domain slugs in PostgreSQL."""
        if not _is_real_session(session):
            return []
        from monika.infrastructure.database.repositories.harness_experience_repository import (
            HarnessExperienceRepository,
        )

        repo = HarnessExperienceRepository(session)
        return await repo.list_domains()

    async def list_domains_async(self, *, session: Any = None) -> list[str]:
        """List registered domain slugs across local storage and PostgreSQL."""
        domains = set(self.list_domains())
        if _is_real_session(session):
            domains.update(await self.list_domains_db(session))
            return sorted(domains)

        if self._should_auto_db():
            try:
                async with self._db_session(write=False) as db_sess:
                    domains.update(await self.list_domains_db(db_sess))
            except Exception as db_err:
                logger.debug(f"[HarnessLibrary] PostgreSQL domain list skipped: {db_err}")
        return sorted(domains)

    def list_entries(self, domain: str) -> list[str]:
        """Lists all run IDs in a domain."""
        slug = sanitize_domain_slug(domain)
        harnesses_dir = self.root / slug / "harnesses"
        if not harnesses_dir.is_dir():
            return []
        return sorted(p.name for p in harnesses_dir.iterdir() if p.is_dir())

    async def list_entries_db(self, session: Any, domain: str) -> list[str]:
        """List persisted run IDs for a domain from PostgreSQL."""
        if not _is_real_session(session):
            return []
        from monika.infrastructure.database.repositories.harness_experience_repository import (
            HarnessExperienceRepository,
        )

        repo = HarnessExperienceRepository(session)
        records = await repo.list_entries(sanitize_domain_slug(domain))
        return [str(rec.run_id) for rec in records]

    async def list_entries_async(self, domain: str, *, session: Any = None) -> list[str]:
        """List run IDs for a domain across local snapshots and PostgreSQL."""
        local_entries = self.list_entries(domain)
        seen = set(local_entries)
        db_entries: list[str] = []
        if _is_real_session(session):
            db_entries = await self.list_entries_db(session, domain)
        elif self._should_auto_db():
            try:
                async with self._db_session(write=False) as db_sess:
                    db_entries = await self.list_entries_db(db_sess, domain)
            except Exception as db_err:
                logger.debug(f"[HarnessLibrary] PostgreSQL entry list skipped: {db_err}")

        merged = list(local_entries)
        for run_id in db_entries:
            if run_id not in seen:
                merged.append(run_id)
                seen.add(run_id)
        return sorted(merged)

    def get_latest_harness(self, domain: str) -> Optional[HarnessTree]:
        """Loads the most recently adopted harness tree for this domain."""
        entries = self.list_entries(domain)
        if not entries:
            return None
        latest_run = entries[-1]
        slug = sanitize_domain_slug(domain)
        h_dir = self.root / slug / "harnesses" / latest_run / "harness"
        if h_dir.is_dir():
            return HarnessTree.load_from_directory(h_dir, self.spec)
        return None

    async def get_latest_harness_db(self, session: Any, domain: str) -> Optional[HarnessTree]:
        """Load the latest HarnessTree snapshot for a domain from PostgreSQL."""
        if not _is_real_session(session):
            return None
        from monika.infrastructure.database.repositories.harness_experience_repository import (
            HarnessExperienceRepository,
        )

        repo = HarnessExperienceRepository(session)
        latest = await repo.get_latest_entry(sanitize_domain_slug(domain))
        if latest is None or not isinstance(latest.tree_snapshot, Mapping) or not latest.tree_snapshot:
            return None
        return HarnessTree.from_dict(dict(latest.tree_snapshot), spec=self.spec)

    async def get_latest_harness_async(self, domain: str, *, session: Any = None) -> Optional[HarnessTree]:
        """Resolve latest HarnessTree from PostgreSQL first, falling back to local disk."""
        if _is_real_session(session):
            db_tree = await self.get_latest_harness_db(session, domain)
            if db_tree is not None:
                return db_tree
        elif self._should_auto_db():
            try:
                async with self._db_session(write=False) as db_sess:
                    db_tree = await self.get_latest_harness_db(db_sess, domain)
                    if db_tree is not None:
                        return db_tree
            except Exception as db_err:
                logger.debug(f"[HarnessLibrary] PostgreSQL latest harness load skipped: {db_err}")
        return self.get_latest_harness(domain)

    def format_domain_lessons_for_prompt(self, domain: str, max_lessons: int = 4) -> str:
        """
        Extracts recent lessons from this domain into a concise markdown section for prompt injection.
        """
        slug = sanitize_domain_slug(domain)
        entries = self.list_entries(slug)
        if not entries:
            return ""

        recent = entries[-max_lessons:]
        lines = [f"### Historical Domain Lessons ({slug}):"]
        for r_id in recent:
            exp_file = self.root / slug / "harnesses" / r_id / "EXPERIENCE.md"
            if exp_file.is_file():
                txt = exp_file.read_text(encoding="utf-8")
                m = re.search(r"## Lesson.*?\n(.*?)(?=\n##|\Z)", txt, re.S)
                if m:
                    lines.append(f"- **[{r_id}]**: {m.group(1).strip()}")

        return "\n".join(lines) if len(lines) > 1 else ""

    async def format_domain_lessons_for_prompt_db(
        self,
        session: Any,
        domain: str,
        max_lessons: int = 4,
    ) -> str:
        """Format recent domain lessons from PostgreSQL for prompt injection."""
        if not _is_real_session(session):
            return ""
        from monika.infrastructure.database.repositories.harness_experience_repository import (
            HarnessExperienceRepository,
        )

        slug = sanitize_domain_slug(domain)
        repo = HarnessExperienceRepository(session)
        records = await repo.get_recent_lessons(slug, max_lessons=max_lessons)
        if not records:
            return ""
        lines = [f"### Historical Domain Lessons ({slug}):"]
        for rec in records:
            lesson_txt = str(rec.lesson or "").strip()
            if lesson_txt:
                lines.append(f"- **[{rec.run_id}]**: {lesson_txt}")
        return "\n".join(lines) if len(lines) > 1 else ""

    async def format_domain_lessons_for_prompt_async(
        self,
        domain: str,
        max_lessons: int = 4,
        *,
        session: Any = None,
    ) -> str:
        """Load domain lessons from PostgreSQL first, falling back to local disk snapshots."""
        if _is_real_session(session):
            db_text = await self.format_domain_lessons_for_prompt_db(session, domain, max_lessons=max_lessons)
            if db_text:
                return db_text
        elif self._should_auto_db():
            try:
                async with self._db_session(write=False) as db_sess:
                    db_text = await self.format_domain_lessons_for_prompt_db(db_sess, domain, max_lessons=max_lessons)
                    if db_text:
                        return db_text
            except Exception as db_err:
                logger.debug(f"[HarnessLibrary] PostgreSQL lesson lookup skipped: {db_err}")
        return self.format_domain_lessons_for_prompt(domain, max_lessons=max_lessons)
