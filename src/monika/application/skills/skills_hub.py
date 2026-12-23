# ==============================================================================
# File: skills/skills_hub.py
# ==============================================================================

"""
Universal Skills Hub & Progressive Skill Runtime.
Standardized skill management, progressive disclosure, and dynamic execution engine.

Key Architectural Capabilities:
  1. Standardized Directory Format (SKILL.md):
     Skills are organized in self-contained folders containing a primary SKILL.md
     with YAML frontmatter (name, description <= 60 chars, version, platforms, conditions,
     required_environment_variables, metadata) and optional subdirectories:
       - references/ (*.md technical references)
       - templates/ (code and config templates)
       - scripts/ (ready-to-run automation scripts)
       - assets/ (static files)

  2. Two-Tier Progressive Disclosure:
     - Tier 1 (skills_list): Injects only compact index (name, description, category).
     - Tier 2 (skill_view): Reads full instructions and discovers linked files on-demand.
     - Deduplication: Computes content fingerprint to return cached stub if already loaded.

  3. Dynamic Runtime Preprocessing:
     - Template Variable Substitution: Replaces ${MONIKA_SKILL_DIR} and ${MONIKA_SESSION_ID}.
     - Inline Shell Execution: Evaluates !`command` expressions in subshell before prompt injection.
"""

from __future__ import annotations

import collections
import copy
import hashlib
import json
import logging
import re
import shutil
from dataclasses import dataclass, field
from pathlib import Path
from typing import Any, Dict, List, Optional, Tuple

from monika.application.skills.skills_guard import SkillAuditReport, SkillsGuard
from monika.core.paths import get_runtime_skills_dir, get_skills_dir
from monika.core.security.supply_chain_quarantine import SupplyChainQuarantine

logger = logging.getLogger("TradingAgent.Skills.SkillsHub")
_FRONTMATTER_CACHE: Dict[bytes, Dict[str, Any]] = {}

MAX_DESCRIPTION_LENGTH = 80


@dataclass
class SkillMetadata:
    name: str
    description: str
    category: str
    path: str
    version: str = "1.0.0"
    platforms: List[str] = field(default_factory=lambda: ["windows", "linux", "macos"])
    conditions: Dict[str, Any] = field(default_factory=dict)
    required_env: List[str] = field(default_factory=list)
    tags: List[str] = field(default_factory=list)
    linked_files: Dict[str, List[str]] = field(default_factory=dict)
    provenance: Optional[Dict[str, Any]] = None


class SkillsHub:
    """
    Discovers, validates, caches, and formats skills across local directories.
    """

    def __init__(self, search_directories: Optional[List[str]] = None):
        base_dir = get_skills_dir()
        rt_dir = get_runtime_skills_dir()
        self.search_directories = search_directories or [
            str(base_dir / "general"),
            str(base_dir / "trading"),
            str(base_dir / "crystallized"),
            str(rt_dir / "trading"),
            str(rt_dir / "crystallized"),
        ]
        self._skills: Dict[str, SkillMetadata] = {}
        self._playbooks: Dict[str, SkillMetadata] = {}
        self._loaded_fingerprints: collections.OrderedDict[str, float] = collections.OrderedDict()
        self._max_fingerprints: int = 512
        self.discover_skills()

    def discover_skills(self) -> int:
        """
        Recursively scans configured directories for SKILL.md or <name>.md skill definitions,
        and indexes micro-playbooks separately to avoid inflating Tier 1 prompt indices.
        """
        self._skills.clear()
        self._playbooks.clear()
        for base_dir in self.search_directories:
            p = Path(base_dir)
            if not p.exists():
                continue

            for skill_file in p.glob("**/SKILL.md"):
                if any(part.startswith(".") or part.startswith("_") for part in skill_file.relative_to(p).parts):
                    continue
                self._load_skill_file(skill_file)

            # Also support legacy direct .md files in the root of category folders
            for skill_file in p.glob("*.md"):
                if skill_file.name != "SKILL.md" and not skill_file.name.startswith((".", "_")):
                    self._load_skill_file(skill_file)

        self.discover_playbooks()
        logger.info(
            f"[SkillsHub] Discovered {len(self._skills)} skills and {len(self._playbooks)} active playbooks "
            f"across {len(self.search_directories)} paths."
        )
        return len(self._skills)

    def discover_playbooks(self) -> int:
        """
        Index micro-playbooks (*.md inside playbooks directories) into a dedicated searchable
        registry without polluting Tier 1 system prompt indices.
        """
        from monika.core.paths import get_runtime_playbooks_dir

        self._playbooks.clear()
        playbook_dirs: List[Path] = []
        base_dir = get_skills_dir()
        for candidate in (get_runtime_playbooks_dir(), base_dir / "crystallized", base_dir / "trading" / "playbooks"):
            if candidate.exists() and candidate not in playbook_dirs:
                playbook_dirs.append(candidate)

        for pb_dir in playbook_dirs:
            md_files = list(sorted(pb_dir.glob("*.md"))) + list(sorted(pb_dir.glob("*/SKILL.md")))
            for pb_file in md_files:
                if pb_file.name.startswith(".") or pb_file.name.startswith("_"):
                    continue
                try:
                    content = pb_file.read_text(encoding="utf-8", errors="replace")
                    frontmatter, _ = self._parse_frontmatter(content)
                    status = str(frontmatter.get("status", "active")).strip().lower()
                    if status == "archived":
                        continue
                    pb_name = str(
                        frontmatter.get("name") or (pb_file.parent.name if pb_file.name == "SKILL.md" else pb_file.stem)
                    ).strip()
                    desc = str(frontmatter.get("description") or f"Micro-playbook for {pb_name}.").strip()
                    pb_sym = str(frontmatter.get("symbol") or "").strip().upper()
                    pb_regime = str(frontmatter.get("regime") or "").strip().lower()
                    pb_tf = str(frontmatter.get("timeframe") or "").strip().upper()
                    conditions = {
                        "symbol": pb_sym,
                        "regime": pb_regime,
                        "timeframe": pb_tf,
                        "status": status,
                        "min_rr": frontmatter.get("min_rr"),
                    }
                    tags = [t for t in (pb_sym.lower(), pb_regime, pb_tf.lower()) if t]
                    self._playbooks[pb_name] = SkillMetadata(
                        name=pb_name,
                        description=desc[:MAX_DESCRIPTION_LENGTH],
                        category="PLAYBOOK",
                        path=str(pb_file.absolute()),
                        version=str(frontmatter.get("version", "1.0.0")),
                        conditions=conditions,
                        tags=tags,
                    )
                except Exception as exc:
                    logger.debug(f"[SkillsHub] Error indexing playbook '{pb_file}': {exc}")

        return len(self._playbooks)

    def _load_skill_file(self, path: Path) -> None:
        """Parses frontmatter and inspects linked directories for a skill."""
        try:
            with open(path, "r", encoding="utf-8", errors="replace") as f:
                content = f.read()

            frontmatter, body = self._parse_frontmatter(content)
            name = frontmatter.get("name", path.parent.name if path.name == "SKILL.md" else path.stem)
            desc = frontmatter.get("description", "Domain procedural skill guidance.")
            folder_cat = path.parent.parent.name if path.name == "SKILL.md" else path.parent.name
            raw_cat = frontmatter.get("category")
            cat = raw_cat.strip() if isinstance(raw_cat, str) and raw_cat.strip() else folder_cat

            # Discover linked files in subdirectories
            skill_folder = path.parent if path.name == "SKILL.md" else path.parent / path.stem
            linked = {}
            if skill_folder.exists() and skill_folder.is_dir():
                for sub in ["references", "templates", "scripts", "assets"]:
                    subdir = skill_folder / sub
                    if subdir.exists() and subdir.is_dir():
                        linked[sub] = [f.name for f in subdir.glob("*") if f.is_file()]

            raw_tags = (
                frontmatter.get("tags")
                or frontmatter.get("triggers")
                or frontmatter.get("metadata", {}).get("tags")
                or frontmatter.get("metadata", {}).get("triggers")
                or []
            )
            if isinstance(raw_tags, str):
                tags_list = [t.strip() for t in raw_tags.split(",") if t.strip()]
            elif isinstance(raw_tags, list):
                tags_list = [str(t).strip() for t in raw_tags if str(t).strip()]
            else:
                tags_list = []

            meta = SkillMetadata(
                name=name,
                description=desc[:MAX_DESCRIPTION_LENGTH],
                category=cat.upper(),
                path=str(path.absolute()),
                version=frontmatter.get("version", "1.0.0"),
                platforms=frontmatter.get("platforms", ["windows", "linux", "macos"]),
                conditions=frontmatter.get("conditions", {}),
                required_env=frontmatter.get("required_environment_variables", []),
                tags=tags_list,
                linked_files=linked,
            )
            self._skills[name] = meta
        except Exception as exc:
            logger.debug(f"[SkillsHub] Error parsing skill file '{path}': {exc}")

    def _parse_frontmatter(self, text: str) -> Tuple[Dict[str, Any], str]:
        """Parses YAML frontmatter delimited by ---."""
        if not text.startswith("---"):
            return {}, text

        parts = text.split("---", 2)
        if len(parts) < 3:
            return {}, text

        raw_yaml = parts[1]
        body = parts[2].lstrip()

        digest = hashlib.blake2b(raw_yaml.encode("utf-8", errors="replace"), digest_size=16).digest()
        cached_meta = _FRONTMATTER_CACHE.get(digest)
        if cached_meta is not None:
            return copy.deepcopy(cached_meta), body

        try:
            import yaml

            loader = getattr(yaml, "CSafeLoader", yaml.SafeLoader)
            meta = yaml.load(raw_yaml, Loader=loader)
            if isinstance(meta, dict):
                if len(_FRONTMATTER_CACHE) > 512:
                    _FRONTMATTER_CACHE.clear()
                _FRONTMATTER_CACHE[digest] = copy.deepcopy(meta)
                return meta, body
        except Exception as exc:
            logger.debug("YAML frontmatter parse skipped in skills_hub: %s", exc)

        meta = {}
        for line in raw_yaml.splitlines():
            line = line.strip()
            if not line or line.startswith("#"):
                continue
            if ":" in line:
                k, v = line.split(":", 1)
                k = k.strip()
                v = v.strip().strip("'\"")
                meta[k] = v

        return meta, body

    def get_skill(self, name: str) -> Optional[SkillMetadata]:
        """Retrieve full SkillMetadata object by name with alias tolerance (including indexed playbooks)."""
        if not name:
            return None
        for registry in (self._skills, self._playbooks):
            if name in registry:
                return registry[name]
            alt = name.replace("_", "-")
            if alt in registry:
                return registry[alt]
            alt2 = name.replace("-", "_")
            if alt2 in registry:
                return registry[alt2]
            for k, v in registry.items():
                if k.lower() in (name.lower(), alt.lower(), alt2.lower()):
                    return v
        return None

    def list_playbooks(
        self,
        symbol: Optional[str] = None,
        regime: Optional[str] = None,
        limit: int = 20,
    ) -> List[Dict[str, Any]]:
        """List active indexed micro-playbooks filtered by symbol and/or regime (zero prompt bloat)."""
        sym_filter = symbol.strip().upper().replace("/", "") if symbol else ""
        reg_filter = regime.strip().lower() if regime else ""
        output: List[Dict[str, Any]] = []
        for name, meta in sorted(self._playbooks.items()):
            pb_sym = str(meta.conditions.get("symbol", "")).upper()
            pb_reg = str(meta.conditions.get("regime", "")).lower()
            if sym_filter and pb_sym != sym_filter and not name.upper().startswith(sym_filter):
                continue
            if reg_filter and reg_filter not in pb_reg and reg_filter not in name.lower():
                continue
            output.append(
                {
                    "name": meta.name,
                    "category": meta.category,
                    "description": meta.description,
                    "symbol": pb_sym,
                    "regime": pb_reg,
                    "timeframe": meta.conditions.get("timeframe"),
                    "tags": meta.tags,
                }
            )
            if len(output) >= limit:
                break
        return output

    def list_skills(self, category: Optional[str] = None) -> List[Dict[str, Any]]:
        """Tier 1 Progressive Disclosure: returns compact metadata list."""
        cat_filter = category.upper() if category else None
        output = []
        for name, meta in sorted(self._skills.items()):
            if cat_filter and meta.category != cat_filter:
                continue
            output.append(
                {
                    "name": meta.name,
                    "category": meta.category,
                    "description": meta.description,
                    "tags": meta.tags,
                    "linked_files": meta.linked_files,
                }
            )
        return output

    def view_skill(self, name: str, file_path: Optional[str] = None, session_id: str = "default") -> Tuple[bool, str]:
        """
        Tier 2 Progressive Disclosure: reads full content, executes inline preprocessing,
        and provides deduplication checking.
        """
        meta = self.get_skill(name)
        if not meta:
            return False, f"Skill '{name}' not found in registry."

        base_path = Path(meta.path)
        skill_dir = base_path.parent if base_path.name == "SKILL.md" else base_path.parent

        target_file = base_path
        if file_path:
            # Viewing a linked file (e.g. references/rules.md)
            candidate = (skill_dir / file_path).resolve()
            if not candidate.is_relative_to(skill_dir.resolve()):
                return False, f"Access denied: path traversal attempt for '{file_path}'."
            if not candidate.exists() or not candidate.is_file():
                return False, f"Linked file '{file_path}' not found for skill '{name}'."
            target_file = candidate

        try:
            with open(target_file, "r", encoding="utf-8", errors="replace") as f:
                content = f.read()

            # Deduplication check on base skill
            if not file_path:
                content_hash = hashlib.sha256(content.encode()).hexdigest()
                dedup_key = f"{session_id}:{name}:{content_hash}"
                if dedup_key in self._loaded_fingerprints:
                    self._loaded_fingerprints.move_to_end(dedup_key)
                    return (
                        True,
                        f"[Skill '{name}' is already active and loaded in this session - instructions unchanged]",
                    )
                self._loaded_fingerprints[dedup_key] = 1.0
                while len(self._loaded_fingerprints) > self._max_fingerprints:
                    self._loaded_fingerprints.popitem(last=False)

            # Preprocessing: Variable substitution
            processed = content.replace("${MONIKA_SKILL_DIR}", str(skill_dir))
            processed = processed.replace("${MONIKA_SESSION_ID}", session_id)

            # Preprocessing: Inline shell execution disabled for institutional safety
            # (RCE prevention: commands embedded in skills will not be executed)
            processed = self._evaluate_inline_shells(processed, str(skill_dir))

            header = f"# Skill: {meta.name} (Category: {meta.category})\n"
            if meta.linked_files and not file_path:
                header += f"Linked resources: {json.dumps(meta.linked_files)}\n\n"

            return True, header + processed
        except Exception as exc:
            return False, f"Error viewing skill '{name}': {exc}"

    def _evaluate_inline_shells(self, text: str, cwd: str) -> str:
        """Disabled for security. Subshell execution in skills is strictly prohibited to prevent RCE."""
        pattern = re.compile(r"!`([^`]+)`")
        matches = pattern.findall(text)
        if matches:
            logger.warning(
                f"[SkillsHub] Blocked {len(matches)} attempt(s) to execute inline shell commands in skill: {matches}"
            )
            return pattern.sub("`[blocked_inline_shell_command]`", text)
        return text

    def audit_skill(self, name: str) -> Optional[SkillAuditReport]:
        """Runs static AST security audit on a registered skill."""
        meta = self._skills.get(name)
        if not meta:
            return None
        base_path = Path(meta.path)
        skill_dir = base_path.parent if base_path.name == "SKILL.md" else base_path.parent
        return SkillsGuard.audit_skill_directory(str(skill_dir), skill_name=name)

    def install_skill(
        self,
        source_dir: str,
        category: str = "general",
        enforce_security: bool = True,
    ) -> Tuple[bool, str, Optional[SkillAuditReport]]:
        """
        Installs a new skill package from local directory into the appropriate category folder,
        subject to strict static AST security audit.
        """
        import time

        src = Path(source_dir)
        if not src.exists() or not src.is_dir():
            return False, f"Source directory '{source_dir}' does not exist.", None

        skill_name = src.name
        # Run supply-chain quarantine gate (typosquatting, release age, digest)
        skill_version = "0.0.0"
        skill_release_date: Any = None
        skill_sha256: Optional[str] = None
        skill_bytes: Optional[bytes] = None
        skill_md = src / "SKILL.md"
        if skill_md.is_file():
            try:
                raw_skill_bytes = skill_md.read_bytes()
                raw_text = raw_skill_bytes.decode("utf-8", errors="replace")
                fm_match = re.match(r"^---\s*\n(.*?)\n---", raw_text, re.DOTALL)
                if fm_match:
                    import yaml

                    fm_data = yaml.safe_load(fm_match.group(1)) or {}
                    if isinstance(fm_data, dict):
                        skill_version = str(fm_data.get("version", skill_version))
                        skill_release_date = fm_data.get("release_date")
                        skill_sha256 = fm_data.get("sha256")
                        if skill_sha256:
                            skill_bytes = raw_skill_bytes
            except Exception as fm_err:
                logger.debug(f"[SkillsHub] Frontmatter quarantine inspection notice for '{skill_name}': {fm_err}")

        quarantine_verdict = SupplyChainQuarantine().evaluate_package(
            skill_name,
            skill_version,
            release_date=skill_release_date,
            package_bytes=skill_bytes,
            expected_sha256=skill_sha256,
            require_integrity=bool(skill_sha256 or skill_release_date),
        )
        if enforce_security and not quarantine_verdict.allowed:
            return (
                False,
                f"Supply-chain quarantine rejected skill '{skill_name}' ({quarantine_verdict.status}): {quarantine_verdict.reason}",
                None,
            )

        # Run pre-installation AST security audit
        report = SkillsGuard.audit_skill_directory(str(src), skill_name=skill_name)
        if enforce_security and not report.is_safe:
            findings_summary = "; ".join(f"{f.rule}: {f.message}" for f in report.findings[:3])
            return (
                False,
                f"Security Gate Rejected skill '{skill_name}' (Score: {report.score}/100). Violations: {findings_summary}",
                report,
            )

        from monika.application.skills.trading_skill_linter import TradingSkillLinter

        lint_issues = TradingSkillLinter().lint_directory(src)
        lint_errors = [
            f"{fpath}: {iss.message}"
            for fpath, issues in lint_issues.items()
            for iss in issues
            if iss.severity == "ERROR"
        ]
        if enforce_security and lint_errors:
            return (
                False,
                f"Skill Quality Linter Rejected '{skill_name}': {'; '.join(lint_errors[:3])}",
                report,
            )

        from monika.core.paths import get_skills_dir

        if not category or ".." in category or "/" in category or "\\" in category:
            return False, f"Invalid category '{category}': path traversal or separators forbidden.", report
        if (
            not skill_name
            or ".." in skill_name
            or "/" in skill_name
            or "\\" in skill_name
            or skill_name.startswith(".")
        ):
            return False, f"Invalid skill name '{skill_name}': path traversal or hidden directories forbidden.", report

        clean_cat = re.sub(r"[^a-zA-Z0-9_-]", "", category.strip().lower())
        if not clean_cat:
            return False, f"Invalid category '{category}'.", report

        skills_root = get_skills_dir().resolve()
        target_base = (skills_root / clean_cat / skill_name).resolve()
        if not target_base.is_relative_to(skills_root) or target_base == skills_root:
            return False, f"Security rejection: target path '{target_base}' escapes skills root.", report
        target_base.parent.mkdir(parents=True, exist_ok=True)

        try:
            if target_base.exists():
                shutil.rmtree(target_base)
            shutil.copytree(src, target_base)

            # Discover and reload
            self.discover_skills()
            meta = self._skills.get(skill_name)
            if meta:
                meta.provenance = {
                    "installed_from": str(src.resolve()),
                    "installed_at": time.time(),
                    "audit_score": report.score,
                    "is_safe": report.is_safe,
                }

            return (
                True,
                f"Skill '{skill_name}' installed and verified successfully (Score: {report.score}/100).",
                report,
            )
        except Exception as exc:
            return False, f"Installation failed during file transfer: {exc}", report


def get_skills_hub() -> SkillsHub:
    """Return the active SkillsHub singleton backed by UnifiedSkillsRuntime."""
    from monika.application.skills.unified_runtime import get_skills_runtime

    return get_skills_runtime().hub
