"""
Output Spill Store for Large Artifacts (Phase 7.4).
Offloads oversized tool outputs, news transcripts, and raw order book data to disk,
returning bounded head/tail previews to context to preserve LLM token budgets.
"""

import hashlib
import logging
import os
from pathlib import Path
from typing import Any, Dict, Optional, Union

from monika.core.serialization import fast_json

logger = logging.getLogger("TradingAgent.SpillStore")

DEFAULT_SPILL_DIR = Path("data/spill_store")


class SpillStore:
    """Local artifact store for offloading bulky contextual data with preview generation."""

    _instance: Optional["SpillStore"] = None

    @classmethod
    def get_instance(cls, base_dir: Optional[Union[str, Path]] = None, max_preview_chars: int = 1200) -> "SpillStore":
        if cls._instance is None:
            cls._instance = cls(base_dir=base_dir, max_preview_chars=max_preview_chars)
        return cls._instance

    @classmethod
    def reset(cls) -> None:
        cls._instance = None

    def __init__(self, base_dir: Optional[Union[str, Path]] = None, max_preview_chars: int = 1200):
        self.base_dir = Path(base_dir) if base_dir else DEFAULT_SPILL_DIR
        self.base_dir.mkdir(parents=True, exist_ok=True)
        self.max_preview_chars = max_preview_chars

    @staticmethod
    def generate_preview(text: str, max_chars: int = 1200, head_ratio: float = 0.7) -> str:
        """Generate bounded head/tail preview of large text content."""
        if not text or len(text) <= max_chars:
            return text

        head_len = int(max_chars * head_ratio)
        tail_len = max_chars - head_len
        omitted = len(text) - (head_len + tail_len)

        head = text[:head_len]
        tail = text[-tail_len:] if tail_len > 0 else ""
        return f"{head}\n\n[... {omitted:,} characters spilled to disk for context budget ...]\n\n{tail}"

    def spill_artifact(
        self,
        content: Union[str, dict, list],
        artifact_type: str = "generic",
        artifact_id: Optional[str] = None,
        preview_chars: Optional[int] = None,
    ) -> Dict[str, Any]:
        """Save large artifact payload to disk and return metadata with bounded preview."""
        if isinstance(content, (dict, list)):
            serialized = fast_json.dumps(content, indent=2, default=str)
            is_json = True
        else:
            serialized = str(content)
            is_json = False

        from monika.core.security.log_redactor import redact_sensitive_text

        serialized = redact_sensitive_text(serialized)
        size_bytes = len(serialized.encode("utf-8"))
        if not artifact_id:
            digest = hashlib.sha256(serialized.encode("utf-8")).hexdigest()[:16]
            artifact_id = f"{artifact_type}_{digest}"
        else:
            artifact_id = Path(artifact_id).name  # Prevent directory traversal

        ext = ".json" if is_json else ".txt"
        file_path = (self.base_dir / f"{artifact_id}{ext}").resolve()
        if not file_path.is_relative_to(self.base_dir.resolve()):
            return {
                "spilled": False,
                "error": "Security boundary violation: target file path is outside base dir",
                "preview": serialized[: (preview_chars or self.max_preview_chars)],
            }

        try:
            file_path.write_text(serialized, encoding="utf-8")
        except Exception as e:
            logger.error(f"[SpillStore] Failed to write artifact {artifact_id}: {e}")
            return {
                "spilled": False,
                "error": str(e),
                "preview": serialized[: (preview_chars or self.max_preview_chars)],
            }

        preview_limit = preview_chars or self.max_preview_chars
        preview = self.generate_preview(serialized, max_chars=preview_limit)

        return {
            "spilled": True,
            "artifact_id": artifact_id,
            "file_path": str(file_path),
            "size_bytes": size_bytes,
            "total_chars": len(serialized),
            "preview": preview,
            "type": artifact_type,
        }

    def load_artifact(self, artifact_id_or_path: str) -> Optional[Union[str, dict, list]]:
        """Retrieve full artifact from disk by ID or direct path, strictly inside base_dir."""
        base_resolved = self.base_dir.resolve()
        target_path = Path(artifact_id_or_path)
        if not target_path.is_absolute():
            candidate = (self.base_dir / target_path).resolve()
            if candidate.exists():
                target_path = candidate
            else:
                for ext in (".json", ".txt"):
                    candidate_ext = (self.base_dir / f"{artifact_id_or_path}{ext}").resolve()
                    if candidate_ext.exists():
                        target_path = candidate_ext
                        break
        else:
            target_path = target_path.resolve()

        # Enforce boundary: must be within self.base_dir
        if not target_path.is_relative_to(base_resolved):
            logger.warning(f"[SpillStore] Security boundary violation: '{artifact_id_or_path}' is outside base dir")
            return None

        if not target_path.exists() or not target_path.is_file():
            logger.warning(f"[SpillStore] Artifact '{artifact_id_or_path}' not found")
            return None

        raw = target_path.read_text(encoding="utf-8")
        if target_path.suffix.lower() == ".json":
            try:
                return fast_json.loads(raw)
            except Exception:
                return raw
        return raw

    def cleanup_expired(self, max_age_seconds: int = 86400) -> int:
        """Purge spilled artifacts older than max_age_seconds (default 24h). Returns count deleted."""
        import time

        now = time.time()
        deleted = 0
        try:
            for p in self.base_dir.glob("*"):
                if p.is_file():
                    try:
                        if now - p.stat().st_mtime > max_age_seconds:
                            p.unlink()
                            deleted += 1
                    except Exception:
                        pass
        except Exception as e:
            logger.warning(f"[SpillStore] Cleanup error: {e}")
        return deleted


def get_spill_store() -> SpillStore:
    """Get or instantiate default SpillStore singleton."""
    return SpillStore.get_instance()
