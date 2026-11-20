# ==============================================================================
# Package: monika.application.agent.harness
# File: path_policy.py
# ==============================================================================

"""
Path Policy & Deliverable Safety Validator.
Validates target file paths for tool operations (patches, reads, writes)
and evaluates deliverable allowlists for non-cron workflows.
"""

from __future__ import annotations

import logging
import os
from pathlib import Path
from typing import Any, Dict, List, Mapping

from monika.core.security.terminal_guard import (
    SecurityViolationError,
    assert_safe_write_path,
)

logger = logging.getLogger("TradingAgent.Agent.Harness.PathPolicy")


class PathPolicy:
    """Validates filesystem path targets for tools."""

    @staticmethod
    def extract_target_paths(tool_name: str, arguments: Any) -> List[str]:
        """Extract filesystem path arguments for safety validation and deliverable tracking."""
        if not isinstance(arguments, dict):
            return []
        if tool_name == "apply_file_patch":
            patch_text = str(arguments.get("patch_text") or "")
            if not patch_text.strip():
                return []
            try:
                from monika.application.analysis.tools.file_patch_engine import V4APatchParser

                extracted: List[str] = []
                for op in V4APatchParser.parse(patch_text):
                    if op.path:
                        extracted.append(str(op.path))
                    if op.new_path:
                        extracted.append(str(op.new_path))
                return extracted
            except Exception:
                return []
        raw_path = (
            arguments.get("path")
            or arguments.get("Path")
            or arguments.get("file_path")
            or arguments.get("filepath")
            or arguments.get("target_file")
            or arguments.get("filename")
            or arguments.get("file")
        )
        return [str(raw_path).strip()] if raw_path and str(raw_path).strip() else []

    @classmethod
    def is_scoped_deliverable_write_allowed(
        cls,
        tool_name: str,
        arguments: Dict[str, Any],
        guard_context: Mapping[str, Any],
    ) -> bool:
        """Allow deliverable writes under reports/, deliverables/, or data/reports/ when not running in cron."""
        if (
            bool(guard_context.get("autonomous_cron"))
            or bool(guard_context.get("is_cron"))
            or "cron" in str(guard_context.get("trigger_source") or "").strip().lower()
            or "cron" in str(guard_context.get("stage_name") or "").strip().lower()
        ):
            return False

        target_paths = cls.extract_target_paths(tool_name, arguments)
        if not target_paths:
            return False

        from monika.core.security.terminal_guard import _resolve_repo_root

        env_root = os.environ.get("MONIKA_WRITE_SAFE_ROOT")
        candidate_roots = (
            [Path(env_root).resolve()] if env_root else [Path.cwd().resolve(), _resolve_repo_root().resolve()]
        )
        seen_roots: List[Path] = []
        for root in candidate_roots:
            if root not in seen_roots:
                seen_roots.append(root)

        for raw_tp in target_paths:
            try:
                resolved_str = assert_safe_write_path(raw_tp)
            except SecurityViolationError:
                return False
            resolved = Path(resolved_str).resolve()
            matched_deliverable = False
            for base_root in seen_roots:
                try:
                    rel = resolved.relative_to(base_root)
                except ValueError:
                    continue
                parts = rel.parts
                if not parts or any(part.startswith(".") for part in parts):
                    continue
                first = parts[0].lower()
                if first in ("reports", "deliverables") and len(parts) >= 2:
                    matched_deliverable = True
                    break
                if len(parts) >= 3 and first == "data" and parts[1].lower() == "reports":
                    matched_deliverable = True
                    break
            if not matched_deliverable:
                return False
        return True


__all__ = ["PathPolicy"]
