from pathlib import Path

from monika.core.paths import get_skills_dir

"""
File: analysis/memory/playbook_ledger.py
Audit ledger and content-addressed blob backup system for trading playbooks and skills.
Enables full auditability and 1-click rollback of synthesized or mutated trading rules.
"""

import asyncio
import hashlib
import json
import logging
import os
import threading
from dataclasses import dataclass, field
from datetime import datetime, timezone
from enum import Enum
from typing import Any, Dict, List, Optional

logger = logging.getLogger("TradingAgent.Memory.PlaybookLedger")

_PLAYBOOK_THREAD_LOCK = threading.Lock()


class PlaybookLockRuntime:
    """Manages process-wide async locks for playbook mutations."""

    _async_lock: Optional[asyncio.Lock] = None

    @classmethod
    def get_async_lock(cls) -> asyncio.Lock:
        if cls._async_lock is None:
            cls._async_lock = asyncio.Lock()
        return cls._async_lock

    @classmethod
    def reset(cls) -> None:
        cls._async_lock = None


def get_playbook_async_lock() -> asyncio.Lock:
    """Returns or creates the process-wide asyncio lock for playbook mutations."""
    return PlaybookLockRuntime.get_async_lock()


class PlaybookState(str, Enum):
    CANDIDATE = "candidate"  # Newly generated, undergoing validation
    ACTIVE = "active"  # Proven and approved for production execution
    STALE = "stale"  # Inactive or showing degrading performance (48h cooldown)
    ARCHIVED = "archived"  # Deprecated or rolled back (< 45% WR over 20 trades)


PlaybookStatus = PlaybookState


@dataclass
class PlaybookMetadata:
    name: str
    state: PlaybookState = PlaybookState.CANDIDATE
    created_at: str = field(default_factory=lambda: datetime.now(timezone.utc).isoformat())
    updated_at: str = field(default_factory=lambda: datetime.now(timezone.utc).isoformat())
    trades_count: int = 0
    wins: int = 0
    losses: int = 0
    consecutive_losses: int = 0
    avg_rr: float = 0.0
    win_rate: float = 0.0
    stale_until_ts: Optional[float] = None
    version_hash: Optional[str] = None
    derived_from: Optional[str] = None
    trades: List[Dict[str, Any]] = field(default_factory=list)

    @property
    def status(self) -> PlaybookState:
        return self.state

    @status.setter
    def status(self, val: Any) -> None:
        if isinstance(val, (str, PlaybookState)):
            self.state = PlaybookState(val)
        else:
            self.state = val

    @property
    def total_trades(self) -> int:
        return self.trades_count

    @total_trades.setter
    def total_trades(self, val: int) -> None:
        self.trades_count = val

    @property
    def win_count(self) -> int:
        return self.wins

    @win_count.setter
    def win_count(self, val: int) -> None:
        self.wins = val

    @property
    def loss_count(self) -> int:
        return self.losses

    @loss_count.setter
    def loss_count(self, val: int) -> None:
        self.losses = val

    @property
    def current_win_rate(self) -> float:
        return self.win_rate

    @current_win_rate.setter
    def current_win_rate(self, val: float) -> None:
        self.win_rate = val

    @property
    def current_avg_rr(self) -> float:
        return self.avg_rr

    @current_avg_rr.setter
    def current_avg_rr(self, val: float) -> None:
        self.avg_rr = val


@dataclass
class LedgerEntry:
    timestamp: str
    action: str  # "create", "update", "deprecate", "rollback", "delete"
    playbook_name: str
    sha256_hash: str
    reason: str
    author: str = "ai_agent"
    version_id: Optional[str] = None


class PlaybookLedger:
    """
    Manages append-only JSONL ledger (.curator_ledger.jsonl) and
    content-addressed blob storage (.backups/blobs/<sha256>) for playbooks.
    """

    def __init__(self, playbooks_dir: Optional[str] = None):
        if playbooks_dir:
            self.playbooks_dir = playbooks_dir
        else:
            from monika.core.paths import get_runtime_playbooks_dir

            self.playbooks_dir = str(get_runtime_playbooks_dir())

        self.ledger_file = os.path.join(self.playbooks_dir, ".curator_ledger.jsonl")
        self.blobs_dir = os.path.join(self.playbooks_dir, ".backups", "blobs")
        os.makedirs(self.blobs_dir, exist_ok=True)

    def record_mutation(
        self,
        playbook_name: str,
        content: str,
        action: str = "update",
        reason: str = "Synthesized rule modification",
        author: str = "ai_agent",
    ) -> str:
        """
        Saves content to blob storage and writes an audit record to the ledger.
        Returns the SHA-256 hash.
        """
        raw_bytes = content.encode("utf-8")
        blob_hash = hashlib.sha256(raw_bytes).hexdigest()

        with _PLAYBOOK_THREAD_LOCK:
            # 1. Save blob
            blob_path = os.path.join(self.blobs_dir, blob_hash)
            if not os.path.exists(blob_path):
                with open(blob_path, "wb") as bf:
                    bf.write(raw_bytes)

            # 2. Append ledger entry
            now_iso = datetime.now(timezone.utc).isoformat()
            entry = {
                "timestamp": now_iso,
                "action": action,
                "playbook_name": playbook_name,
                "sha256_hash": blob_hash,
                "reason": reason,
                "author": author,
            }
            with open(self.ledger_file, "a", encoding="utf-8") as lf:
                lf.write(json.dumps(entry) + "\n")

            logger.info(f"[PlaybookLedger] Recorded {action} on '{playbook_name}' [hash={blob_hash[:12]}]")
        return blob_hash

    def list_history(self, playbook_name: Optional[str] = None) -> List[Dict[str, Any]]:
        """List mutation history from the ledger, optionally filtered by playbook."""
        if not os.path.exists(self.ledger_file):
            return []

        entries = []
        with open(self.ledger_file, "r", encoding="utf-8") as lf:
            for line in lf:
                line = line.strip()
                if not line:
                    continue
                try:
                    data = json.loads(line)
                    if playbook_name is None or data.get("playbook_name") == playbook_name:
                        entries.append(data)
                except Exception:
                    continue
        return entries

    def rollback(self, playbook_name: str, target_hash: Optional[str] = None) -> bool:
        """
        Rolls back a playbook to a previous version from blob storage.
        If target_hash is None, rolls back to the immediate prior version.
        """
        from pathlib import Path

        if not playbook_name or "/" in playbook_name or "\\" in playbook_name or ".." in playbook_name:
            raise ValueError(f"Invalid playbook name (path traversal rejected): {playbook_name!r}")
        clean_pb_name = os.path.basename(playbook_name).removesuffix(".md")
        if not clean_pb_name or clean_pb_name in (".", ".."):
            raise ValueError(f"Invalid playbook name: {playbook_name!r}")
        base_dir = Path(self.playbooks_dir).resolve()
        playbook_path = (base_dir / f"{clean_pb_name}.md").resolve()
        if not playbook_path.is_relative_to(base_dir):
            raise ValueError(f"Path traversal detected for playbook: {playbook_name!r}")

        history = self.list_history(playbook_name)
        if len(history) < 2 and target_hash is None:
            logger.warning(f"[PlaybookLedger] Cannot rollback '{playbook_name}': insufficient history.")
            return False

        chosen_hash = target_hash
        if not chosen_hash:
            # Pick the second-to-last entry's hash
            chosen_hash = history[-2]["sha256_hash"]

        blob_path = os.path.join(self.blobs_dir, chosen_hash)
        if not os.path.exists(blob_path):
            logger.error(f"[PlaybookLedger] Blob {chosen_hash} not found in backup storage.")
            return False

        with open(blob_path, "rb") as bf:
            restored_content = bf.read().decode("utf-8")

        with open(playbook_path, "w", encoding="utf-8") as pf:
            pf.write(restored_content)

        # Record rollback action in ledger
        self.record_mutation(
            playbook_name=playbook_name,
            content=restored_content,
            action="rollback",
            reason=f"Rolled back to version {chosen_hash[:12]}",
            author="operator",
        )
        logger.info(f"[PlaybookLedger] Successfully rolled back '{playbook_name}' to {chosen_hash[:12]}")
        return True


__all__ = [
    "LedgerEntry",
    "PlaybookLedger",
    "PlaybookState",
    "PlaybookStatus",
    "PlaybookMetadata",
    "get_playbook_async_lock",
]
