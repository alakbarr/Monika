# ==============================================================================
# File: core/security/estop.py
# ==============================================================================

"""
Emergency Stop (ESTOP) File-Level Sentinel System.

Provides a fail-safe, OS-level circuit breaker via sentinel file ($MONIKA_HOME/ESTOP).
If the ESTOP file exists (or if an OSError occurs during probing), ESTOP is active.

Invariants:
1. Fail-Safe: If filesystem probe fails, fail-closed (ESTOP considered ACTIVE).
2. Graceful In-Flight Preservation: ESTOP blocks NEW tasks, orders, and turns from
   starting. Currently executing tool calls and atomic trades finish safely.
3. Operator Authority: Agent tools NEVER call disarm_estop(); only operator
   CLI/Dashboard actions may disarm after verifying remediation.
"""

from __future__ import annotations

from datetime import UTC, datetime
import json
import logging
import os
from pathlib import Path
from typing import Any, Dict, Optional

from monika.core.paths import atomic_write_text, get_base_dir, get_repo_root

logger = logging.getLogger("TradingAgent.Agent.ESTOP")


class ESTOPActiveError(Exception):
    """Raised when an operation is rejected because ESTOP is armed."""

    def __init__(self, message: str = "Emergency Stop (ESTOP) is active. New actions blocked.", reason: str = ""):
        super().__init__(message)
        self.reason = reason


def get_estop_file_path() -> Path:
    """Resolve authoritative path to the ESTOP sentinel file."""
    monika_home = os.environ.get("MONIKA_HOME")
    if monika_home:
        return Path(monika_home) / "ESTOP"

    try:
        return get_repo_root() / "ESTOP"
    except Exception as exc:
        logger.debug("Repo root resolution unavailable for ESTOP, using base_dir: %s", exc)

    base_estop = get_base_dir() / "ESTOP"
    if base_estop.exists():
        return base_estop
    return Path(__file__).resolve().parents[4] / "ESTOP"


def get_estop_candidate_paths() -> list[Path]:
    """Returns all potential sentinel paths checked for ESTOP state."""
    candidate_paths: list[Path] = []
    primary = get_estop_file_path()
    candidate_paths.append(primary)

    for cand in (
        get_repo_root() / "ESTOP",
        get_base_dir() / "ESTOP",
        Path(__file__).resolve().parents[4] / "ESTOP",
        Path.cwd() / "ESTOP",
    ):
        if cand not in candidate_paths:
            candidate_paths.append(cand)
    return candidate_paths


def is_estop_active() -> bool:
    """
    Check if ESTOP sentinel file is present in any authoritative path.
    Fail-closed: returns True on unexpected OSError probing the filesystem.
    """
    for path in get_estop_candidate_paths():
        try:
            if path.exists():
                logger.critical(f"[ESTOP] Emergency Stop Sentinel File DETECTED at {path}!")
                return True
        except OSError as e:
            logger.critical(f"[ESTOP] OSError probing ESTOP sentinel at {path}: {e}. Failing safe (ESTOP ACTIVE).")
            return True
    return False


def get_estop_details() -> Optional[Dict[str, Any]]:
    """Retrieve metadata stored in the ESTOP sentinel file, if present."""
    if not is_estop_active():
        return None
    for path in get_estop_candidate_paths():
        try:
            if path.exists():
                raw = path.read_text(encoding="utf-8").strip()
                if raw:
                    return json.loads(raw)
                return {"reason": "ESTOP sentinel file exists (empty payload)", "armed_at": "unknown"}
        except Exception as e:
            logger.debug(f"[ESTOP] Failed to parse ESTOP file payload at {path}: {e}")
    return {"reason": "ESTOP active (unreadable payload)", "armed_at": "unknown"}


def arm_estop(
    reason: str = "Manual Emergency Stop initiated",
    actor: str = "operator",
    *,
    fsync: bool = True,
) -> Path:
    """Create the ESTOP sentinel file atomically with metadata."""
    path = get_estop_file_path()
    path.parent.mkdir(parents=True, exist_ok=True)
    payload = {
        "status": "ARMED",
        "reason": reason,
        "actor": actor,
        "armed_at": datetime.now(UTC).isoformat(),
        "pid": os.getpid(),
    }
    atomic_write_text(path, json.dumps(payload, indent=2), encoding="utf-8", fsync=fsync)
    logger.critical(f"[ESTOP] *** ESTOP ARMED by {actor}: '{reason}' (sentinel: {path}) ***")
    return path


def disarm_estop() -> bool:
    """Remove all ESTOP sentinel files found across candidate paths."""
    removed_any = False
    for path in get_estop_candidate_paths():
        try:
            if path.exists():
                path.unlink()
                removed_any = True
                logger.warning(f"[ESTOP] ESTOP DISARMED. Sentinel file removed from {path}.")
        except Exception as e:
            logger.error(f"[ESTOP] Failed to remove sentinel at {path}: {e}")
    return removed_any


def check_estop_or_raise(action_label: str = "Action") -> None:
    """Convenience assertion: raises ESTOPActiveError if ESTOP is armed."""
    if is_estop_active():
        details = get_estop_details() or {}
        reason = details.get("reason", "ESTOP active")
        raise ESTOPActiveError(
            message=f"{action_label} BLOCKED: Emergency Stop (ESTOP) is currently active. Reason: {reason}",
            reason=str(reason),
        )


__all__ = [
    "ESTOPActiveError",
    "get_estop_file_path",
    "get_estop_candidate_paths",
    "is_estop_active",
    "get_estop_details",
    "arm_estop",
    "disarm_estop",
    "check_estop_or_raise",
]
