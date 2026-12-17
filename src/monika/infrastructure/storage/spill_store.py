# ==============================================================================
# File: infrastructure/storage/spill_store.py
# Canonical Output Spill Store for Large Artifacts & Session Tool Outputs
# ==============================================================================

"""Canonical Output Spill Store (Single Source of Truth — Decision 5).

Unifies general artifact spilling (`spill_artifact` / `load_artifact` /
`cleanup_expired`) and session-isolated tool spill storage (`save_text` /
`reap_expired` / `clean_session`) with:
- Canonical `get_data_dir()` path resolution (no CWD-relative `data/` writes).
- Secret redaction via `redact_sensitive_text` before disk persistence.
- Path traversal immunity (`encode_safe_segment` + `.is_relative_to()` check).
- Atomic artifact writes via `atomic_write_text` or exclusive `O_CREAT|O_EXCL`.
"""

from __future__ import annotations

from dataclasses import dataclass
import hashlib
import logging
import os
from pathlib import Path
import shutil
import sys
import time
from typing import Any, Dict, Optional, Union
import uuid

from monika.core.container import (
    ContainerSingletonMeta,
    clear_container_singleton,
    resolve_container_singleton,
)
from monika.core.paths import atomic_write_text, get_data_dir
from monika.core.security.log_redactor import redact_sensitive_text
from monika.core.serialization import fast_json

logger = logging.getLogger("TradingAgent.SpillStore")

_DEFAULT_MAX_SPILL_STORAGE_BYTES = 250 * 1024 * 1024  # 250 MB
_DEFAULT_SPILL_TTL_SECONDS = 48 * 3600.0  # 48 hours


def get_default_spill_dir() -> Path:
    """Resolve OS-appropriate default spill directory respecting MONIKA_DATA_DIR/MONIKA_HOME."""
    if os.environ.get("MONIKA_DATA_DIR") or os.environ.get("MONIKA_HOME"):
        return get_data_dir() / "tool_spill"
    if sys.platform == "win32" and "LOCALAPPDATA" in os.environ:
        return Path(os.environ["LOCALAPPDATA"]) / "monika" / "tool_spill"
    return get_data_dir() / "tool_spill"


def encode_safe_segment(name: str) -> str:
    """Encode string for safe filesystem usage.

    Keeps [A-Za-z0-9._-] (except ~) literal. Encodes any other character
    as ~XXXX uppercase 4-digit hex. Encodes '.' as ~002E and '..' as ~002E~002E.
    """
    if name == ".":
        return "~002E"
    if name == "..":
        return "~002E~002E"

    out: list[str] = []
    for char in name:
        code = ord(char)
        if (
            ("A" <= char <= "Z") or ("a" <= char <= "z") or ("0" <= char <= "9") or char in (".", "_", "-")
        ) and char != "~":
            out.append(char)
        else:
            out.append(f"~{code:04X}")
    return "".join(out)


@dataclass(frozen=True, slots=True)
class SpillRef:
    """Reference to spilled output stored on disk."""

    locator: str
    bytes_total: int
    omitted_bytes: int
    retrieval_hint: str


class SpillStore(metaclass=ContainerSingletonMeta):
    """Unified artifact and session-isolated tool output store."""

    _singleton_key = "singleton:spill_store"

    @classmethod
    def get_instance(cls, base_dir: Optional[Union[str, Path]] = None, max_preview_chars: int = 1200) -> SpillStore:
        return resolve_container_singleton(
            cls._singleton_key,
            lambda: cls(base_dir=base_dir, max_preview_chars=max_preview_chars),
        )

    @classmethod
    def reset(cls) -> None:
        clear_container_singleton(cls._singleton_key)

    def __init__(
        self,
        base_dir: Optional[Union[str, Path]] = None,
        max_preview_chars: int = 1200,
        *,
        root_dir: Optional[Union[str, Path]] = None,
    ) -> None:
        resolved = root_dir if root_dir is not None else base_dir
        self.base_dir = Path(resolved) if resolved is not None else (get_data_dir() / "spill_store")
        self.root_dir = Path(resolved) if resolved is not None else get_default_spill_dir()
        self.max_preview_chars = max_preview_chars
        if base_dir is not None and root_dir is None:
            self.base_dir.mkdir(parents=True, exist_ok=True)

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
        """Save large artifact payload to disk atomically and return metadata with bounded preview."""
        if isinstance(content, (dict, list)):
            serialized = fast_json.dumps(content, indent=2, default=str)
            is_json = True
        else:
            serialized = str(content)
            is_json = False

        serialized = redact_sensitive_text(serialized)
        size_bytes = len(serialized.encode("utf-8"))
        if not artifact_id:
            digest = hashlib.sha256(serialized.encode("utf-8")).hexdigest()[:16]
            artifact_id = f"{encode_safe_segment(artifact_type)}_{digest}"
        else:
            artifact_id = encode_safe_segment(Path(artifact_id).name)

        self.base_dir.mkdir(parents=True, exist_ok=True)
        ext = ".json" if is_json else ".txt"
        file_path = (self.base_dir / f"{artifact_id}{ext}").resolve()
        if not file_path.is_relative_to(self.base_dir.resolve()):
            return {
                "spilled": False,
                "error": "Security boundary violation: target file path is outside base dir",
                "preview": serialized[: (preview_chars or self.max_preview_chars)],
            }

        try:
            atomic_write_text(file_path, serialized)
        except Exception as e:
            logger.error("[SpillStore] Failed to write artifact %s: %s", artifact_id, e)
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

        if not target_path.is_relative_to(base_resolved):
            logger.warning("[SpillStore] Security boundary violation: '%s' is outside base dir", artifact_id_or_path)
            return None

        if not target_path.exists() or not target_path.is_file():
            logger.warning("[SpillStore] Artifact '%s' not found", artifact_id_or_path)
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
        now = time.time()
        deleted = 0
        try:
            if not self.base_dir.exists():
                return 0
            for p in self.base_dir.glob("*"):
                if p.is_file():
                    try:
                        if now - p.stat().st_mtime > max_age_seconds:
                            p.unlink()
                            deleted += 1
                    except Exception as exc:
                        logger.debug("SpillStore prune skipped %s: %s", p, exc)
        except Exception as e:
            logger.warning("[SpillStore] Cleanup error: %s", e)
        return deleted

    def get_session_dir(self, session_id: str) -> Path:
        session_hash = hashlib.sha256(session_id.encode("utf-8")).hexdigest()[:12]
        return self.root_dir / f"session-{session_hash}"

    def reap_expired(
        self,
        ttl_seconds: float = _DEFAULT_SPILL_TTL_SECONDS,
        max_bytes: int = _DEFAULT_MAX_SPILL_STORAGE_BYTES,
    ) -> int:
        """Evicts spilled files older than ttl_seconds or until total storage is below max_bytes."""
        if not self.root_dir.exists():
            return 0

        now = time.time()
        files_info: list[tuple[Path, float, int]] = []
        total_size = 0
        evicted_count = 0

        for p in self.root_dir.rglob("*.txt"):
            if p.is_file():
                try:
                    stat = p.stat()
                    if now - stat.st_mtime > ttl_seconds:
                        p.unlink(missing_ok=True)
                        evicted_count += 1
                        continue
                    files_info.append((p, stat.st_mtime, stat.st_size))
                    total_size += stat.st_size
                except Exception as exc:
                    logger.debug("Skipping spill TTL eviction for %s: %s", p, exc)
                    continue

        if total_size > max_bytes:
            files_info.sort(key=lambda x: x[1])
            for p, _, sz in files_info:
                try:
                    p.unlink(missing_ok=True)
                    evicted_count += 1
                    total_size -= sz
                    if total_size <= max_bytes:
                        break
                except Exception as exc:
                    logger.debug("Skipping spill LRU eviction for %s: %s", p, exc)
                    continue

        return evicted_count

    def clean_session(self, session_id: str) -> bool:
        """Clean all spilled files for a specific session upon archival."""
        session_dir = self.get_session_dir(session_id)
        if session_dir.exists() and session_dir.is_dir():
            shutil.rmtree(session_dir, ignore_errors=True)
            return True
        return False

    def save_text(self, session_id: str, tool_name: str, content: str) -> SpillRef:
        session_dir = self.get_session_dir(session_id)
        session_dir.mkdir(parents=True, exist_ok=True, mode=0o700)

        self.reap_expired()

        safe_tool = encode_safe_segment(tool_name)
        timestamp_ns = time.time_ns()
        random_suffix = uuid.uuid4().hex[:8]
        filename = f"{safe_tool}_{timestamp_ns}_{random_suffix}.txt"
        file_path = session_dir / filename

        redacted_content = redact_sensitive_text(content)
        content_bytes = redacted_content.encode("utf-8")
        fd = os.open(str(file_path), os.O_WRONLY | os.O_CREAT | os.O_EXCL, 0o600)
        try:
            os.write(fd, content_bytes)
        finally:
            os.close(fd)

        locator = str(file_path)
        return SpillRef(
            locator=locator,
            bytes_total=len(content_bytes),
            omitted_bytes=0,
            retrieval_hint=f"Use read_file with offset/limit or grep_search to inspect {locator}",
        )


def get_spill_store() -> SpillStore:
    """Get or instantiate default SpillStore singleton."""
    return SpillStore.get_instance()


__all__ = [
    "SpillRef",
    "SpillStore",
    "encode_safe_segment",
    "get_default_spill_dir",
    "get_spill_store",
]
