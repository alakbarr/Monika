"""Filesystem observation policy ensuring edit safety.

Provides ObservedStateGate:
- Tracks exact filesystem state (mtime_ns, size, sha256) upon reading, scoped by session_id.
- Uses a bounded LRU OrderedDict (MAX_TRACKED_SESSIONS = 256, NO WeakKeyDictionary).
- Forbids edits/overwrites on files that were never read or truncated during read.
- Forbids edits/overwrites on files that changed on disk since the last read.
- Auto-records post-write states to allow consecutive edits.
"""

from __future__ import annotations

from collections import OrderedDict
from dataclasses import dataclass
import hashlib
import os
from pathlib import Path

MAX_TRACKED_SESSIONS = 256
_DEFAULT_SESSION_ID = "__default__"


@dataclass(frozen=True, slots=True)
class FsVersion:
    """Exact filesystem version snapshot."""

    mtime_ns: int
    size: int
    sha256: str


class ObservedStateGate:
    """Bounded session-scoped gate verifying files have been observed in full prior to mutation."""

    def __init__(self, max_sessions: int = MAX_TRACKED_SESSIONS) -> None:
        self._max_sessions = max(1, int(max_sessions))
        self._sessions: OrderedDict[str, dict[str, FsVersion]] = OrderedDict()

    def _get_session_map(self, session_id: str | None, *, create: bool) -> dict[str, FsVersion] | None:
        sid = session_id or _DEFAULT_SESSION_ID
        if sid in self._sessions:
            self._sessions.move_to_end(sid)
            return self._sessions[sid]
        if not create:
            return None
        while len(self._sessions) >= self._max_sessions:
            self._sessions.popitem(last=False)
        session_map: dict[str, FsVersion] = {}
        self._sessions[sid] = session_map
        return session_map

    def close_session(self, session_id: str) -> None:
        """Explicitly release observed-file state when a session closes."""
        self._sessions.pop(session_id, None)

    def _canonical_path(self, path: str | Path) -> str:
        return os.path.normcase(os.path.realpath(os.path.abspath(str(path))))

    def _compute_version(self, canonical_path: str) -> FsVersion | None:
        if not os.path.exists(canonical_path):
            return None
        st = os.stat(canonical_path)
        with open(canonical_path, "rb") as f:
            content_bytes = f.read()
        sha256_hash = hashlib.sha256(content_bytes).hexdigest()
        return FsVersion(
            mtime_ns=st.st_mtime_ns,
            size=st.st_size,
            sha256=sha256_hash,
        )

    def record_read(
        self,
        path: str | Path,
        truncated: bool = False,
        session_id: str | None = None,
    ) -> FsVersion | None:
        """Record file version upon reading. Ignored if content was truncated."""
        if truncated:
            return None

        canonical = self._canonical_path(path)
        version = self._compute_version(canonical)
        if version is not None:
            s_map = self._get_session_map(session_id, create=True)
            assert s_map is not None
            s_map[canonical] = version
        return version

    def check_write_allowed(
        self,
        path: str | Path,
        session_id: str | None = None,
    ) -> tuple[bool, str | None, str | None]:
        """Verify whether an edit or overwrite is allowed for path.

        Returns (allowed, error_code, error_message).
        """
        canonical = self._canonical_path(path)
        if not os.path.exists(canonical):
            return True, None, None

        s_map = self._get_session_map(session_id, create=False)
        if s_map is None or canonical not in s_map:
            return False, "FS_UNREAD", f"File '{path}' must be read in full before editing or overwriting."

        recorded = s_map[canonical]
        current = self._compute_version(canonical)
        if current is None:
            return True, None, None

        if current.mtime_ns != recorded.mtime_ns or current.size != recorded.size or current.sha256 != recorded.sha256:
            return (
                False,
                "FS_STALE",
                f"File '{path}' has changed on disk since it was last read. Read the file again before editing.",
            )

        return True, None, None

    def record_write(
        self,
        path: str | Path,
        session_id: str | None = None,
    ) -> FsVersion | None:
        """Update observed version after a successful write/edit."""
        canonical = self._canonical_path(path)
        version = self._compute_version(canonical)
        if version is not None:
            s_map = self._get_session_map(session_id, create=True)
            assert s_map is not None
            s_map[canonical] = version
        return version
