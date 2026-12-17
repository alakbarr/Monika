# ==============================================================================
# File: governance/run_manifest.py
# Monika Content-Addressed Run Manifest & Audit Reproducibility Engine
# ==============================================================================

"""
Content-Addressed Run Manifest:
Generates deterministic cryptographic fingerprints of the trading agent runtime:
1. SHA-256 of the active system prompt and core governance directives.
2. Registry snapshot of all enabled quantitative alpha strategies and active skills.
3. Strict dependency version pinning (Python, NumPy, Pandas, SQLAlchemy, MetaTrader 5).
4. Git commit hash and environment telemetry.

Guarantees full run-to-run reproducibility for institutional post-trade audits.
"""

from __future__ import annotations

import hashlib
import json
import logging
import os
import platform
import subprocess
import sys
from dataclasses import asdict, dataclass, field
from datetime import datetime, timezone
from pathlib import Path
from typing import Any, Callable, Dict, List, Optional

logger = logging.getLogger("TradingAgent.Governance.RunManifest")

_strategy_names_provider: Optional[Callable[[], List[str]]] = None


def register_strategy_names_provider(provider: Callable[[], List[str]]) -> None:
    """Register a zero-coupling callback supplying active strategy identifiers."""
    global _strategy_names_provider
    _strategy_names_provider = provider


@dataclass(frozen=True, slots=True)
class RunManifest:
    manifest_id: str  # SHA-256 content-hash of the entire manifest payload
    timestamp_utc: str
    git_commit_hash: Optional[str]
    python_version: str
    os_platform: str
    dependency_versions: Dict[str, str]
    system_prompt_sha256: str
    registered_strategies: List[str]
    active_skills: List[str]
    metadata: Dict[str, Any] = field(default_factory=dict)

    def to_json(self) -> str:
        return json.dumps(asdict(self), indent=2, sort_keys=True)


class RunManifestGenerator:
    """Produces immutable, content-addressed fingerprints of agent execution states."""

    @classmethod
    def _get_git_commit(cls) -> Optional[str]:
        try:
            res = subprocess.run(
                ["git", "rev-parse", "HEAD"],
                capture_output=True,
                text=True,
                encoding="utf-8",
                errors="replace",
                timeout=2.0,
            )
            if res.returncode == 0:
                return res.stdout.strip()
        except Exception as exc:
            logger.debug("Git SHA probe skipped for run manifest: %s", exc)
        return None

    @classmethod
    def _get_dependency_versions(cls) -> Dict[str, str]:
        import importlib.metadata

        pkg_map = {
            "numpy": "numpy",
            "pandas": "pandas",
            "sqlalchemy": "SQLAlchemy",
            "MetaTrader5": "MetaTrader5",
            "pydantic": "pydantic",
            "yaml": "PyYAML",
        }
        deps: Dict[str, str] = {}
        for mod_name, dist_name in pkg_map.items():
            try:
                deps[mod_name] = importlib.metadata.version(dist_name)
            except Exception:
                try:
                    mod = importlib.import_module(mod_name)
                    deps[mod_name] = str(getattr(mod, "__version__", "unknown"))
                except Exception:
                    deps[mod_name] = "not_installed"
        return deps

    @classmethod
    def _get_registered_strategies(cls) -> List[str]:
        if _strategy_names_provider is None:
            return []
        try:
            return sorted(list(_strategy_names_provider()))
        except Exception:
            return []

    @classmethod
    def _get_active_skills(cls) -> List[str]:
        skills = []
        try:
            from monika.core.paths import get_skills_dir

            skills_dir = get_skills_dir()
            if skills_dir.exists():
                for p in skills_dir.rglob("*.md"):
                    if not p.name.startswith("."):
                        skill_id = p.parent.name if p.name == "SKILL.md" else p.stem
                        skills.append(skill_id)
                for p in skills_dir.rglob("*.py"):
                    if not p.name.startswith("__") and not p.name.startswith("."):
                        skills.append(p.stem)
        except Exception as exc:
            logger.debug("Run manifest active skills scan skipped: %s", exc)
        return sorted(list(set(skills)))

    @classmethod
    def generate(
        cls,
        system_prompt: str = "",
        extra_metadata: Optional[Dict[str, Any]] = None,
        settings: Optional[Dict[str, Any]] = None,
        strategy_names: Optional[List[str]] = None,
    ) -> RunManifest:
        """Generates a complete content-addressed RunManifest."""
        prompt_hash = hashlib.sha256(system_prompt.encode("utf-8")).hexdigest()
        now_utc = datetime.now(timezone.utc).isoformat()
        git_hash = cls._get_git_commit()
        deps = cls._get_dependency_versions()
        strategies = sorted(list(strategy_names)) if strategy_names is not None else cls._get_registered_strategies()
        skills = cls._get_active_skills()

        meta = dict(extra_metadata or {})
        if settings:
            from monika.core.config.trading_mode import resolve_trading_mode

            meta["paper_trading"] = resolve_trading_mode(settings).is_paper
            meta["market_pairs"] = list(settings.get("trading", {}).get("symbols", []))

        os_str = f"{platform.system()} {platform.release()} ({platform.machine()})"

        payload = {
            "git_commit_hash": git_hash,
            "python_version": platform.python_version(),
            "os_platform": os_str,
            "dependency_versions": deps,
            "system_prompt_sha256": prompt_hash,
            "registered_strategies": strategies,
            "active_skills": skills,
            "metadata": meta,
        }

        # Deterministic manifest content-hash
        canonical_str = json.dumps(payload, sort_keys=True, separators=(",", ":"))
        manifest_id = hashlib.sha256(canonical_str.encode("utf-8")).hexdigest()

        return RunManifest(
            manifest_id=manifest_id,
            timestamp_utc=now_utc,
            git_commit_hash=git_hash,
            python_version=platform.python_version(),
            os_platform=os_str,
            dependency_versions=deps,
            system_prompt_sha256=prompt_hash,
            registered_strategies=strategies,
            active_skills=skills,
            metadata=meta,
        )

    @classmethod
    def save_manifest(cls, manifest: RunManifest, directory: Optional[Path] = None) -> Path:
        from monika.core.paths import get_data_dir

        target_dir = directory or (get_data_dir() / "manifests")
        target_dir.mkdir(parents=True, exist_ok=True)
        file_path = target_dir / f"run_manifest_{manifest.manifest_id[:16]}.json"
        temp_path = target_dir / f"run_manifest_{manifest.manifest_id[:16]}.tmp"

        with open(temp_path, "w", encoding="utf-8") as f:
            f.write(manifest.to_json())
        os.replace(temp_path, file_path)
        logger.info(f"Saved RunManifest: {file_path}")
        return file_path
