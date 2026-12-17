"""
Trade Trajectory Logger — Decision Tracing for GEPA Prompt Evolution.

Logs the full lifecycle trace of trade decisions (from Stage 1 Macro to MT5 fill & PnL outcome)
in structured JSONL format for offline reflective prompt optimization.
"""

import json
import logging
import os
import sys
from contextlib import contextmanager
from datetime import datetime, timezone
from pathlib import Path
from typing import Any, Dict, List, Optional

from monika.core.security.log_redactor import redact_sensitive_text

logger = logging.getLogger("TradingAgent.TradeTrajectoryLogger")

MAX_TRAJECTORY_LOG_BYTES = 50 * 1024 * 1024  # 50 MB
MAX_BACKUPS = 3


def _sanitize_trajectory_payload(val: Any, max_chars: int = 4000) -> Any:
    """Recursively redact secrets and bound large string outputs in trajectory records."""
    if isinstance(val, str):
        redacted = redact_sensitive_text(val)
        if len(redacted) > max_chars:
            return redacted[:max_chars] + "... [truncated]"
        return redacted
    if isinstance(val, dict):
        return {str(k): _sanitize_trajectory_payload(v, max_chars=max_chars) for k, v in val.items()}
    if isinstance(val, list):
        bounded_list = val[:100]
        return [_sanitize_trajectory_payload(item, max_chars=max_chars) for item in bounded_list]
    if isinstance(val, (int, float, bool)) or val is None:
        return val
    # Fallback for complex objects
    str_val = redact_sensitive_text(str(val))
    if len(str_val) > max_chars:
        return str_val[:max_chars] + "... [truncated]"
    return str_val


@contextmanager
def file_lock(f):
    """Cross-platform advisory file locking (Windows msvcrt / POSIX fcntl)."""
    try:
        if sys.platform == "win32":
            import msvcrt

            pos = f.tell()
            f.seek(0)
            msvcrt.locking(f.fileno(), msvcrt.LK_LOCK, 1)
            f.seek(pos)
        else:
            import fcntl

            fcntl.flock(f.fileno(), fcntl.LOCK_EX)
    except Exception as e:
        logger.debug(f"File locking failed/ignored: {e}")
    try:
        yield
    finally:
        try:
            if sys.platform == "win32":
                import msvcrt

                pos = f.tell()
                f.seek(0)
                msvcrt.locking(f.fileno(), msvcrt.LK_UNLCK, 1)
                f.seek(pos)
            else:
                import fcntl

                fcntl.flock(f.fileno(), fcntl.LOCK_UN)
        except Exception as exc:
            logger.debug("Trajectory file flock unlock skipped: %s", exc)


class TradeTrajectoryLogger:
    """Records trade trajectories into persistent JSONL logs for GEPA evolutionary learning."""

    def __init__(
        self,
        log_path: Optional[str] = None,
        max_bytes: int = MAX_TRAJECTORY_LOG_BYTES,
        backup_count: int = MAX_BACKUPS,
    ):
        self.max_bytes = max_bytes
        self.backup_count = backup_count
        if log_path:
            self.log_path = Path(log_path)
        else:
            from monika.core.paths import get_logs_dir

            base_dir = get_logs_dir()
            base_dir.mkdir(parents=True, exist_ok=True)
            self.log_path = base_dir / "trade_trajectories.jsonl"

    def _rotate_if_needed(self) -> None:
        """Rotates log file if size exceeds max_bytes threshold."""
        try:
            if not self.log_path.exists():
                return
            if self.log_path.stat().st_size < self.max_bytes:
                return
            for i in range(self.backup_count - 1, 0, -1):
                src = self.log_path.with_name(f"{self.log_path.name}.{i}")
                dst = self.log_path.with_name(f"{self.log_path.name}.{i + 1}")
                if src.exists():
                    if dst.exists():
                        dst.unlink()
                    src.rename(dst)
            target = self.log_path.with_name(f"{self.log_path.name}.1")
            if target.exists():
                target.unlink()
            self.log_path.rename(target)
        except Exception as e:
            logger.warning(f"Failed to rotate trade trajectory log: {e}")

    def log_trajectory(
        self,
        symbol: str,
        decision: str,
        fundamental_brief: Optional[Dict[str, Any]] = None,
        specialist_outputs: Optional[Dict[str, Any]] = None,
        debate_verdict: Optional[Dict[str, Any]] = None,
        risk_decision: Optional[Dict[str, Any]] = None,
        execution_details: Optional[Dict[str, Any]] = None,
        pnl_pct: Optional[float] = None,
        mae_points: Optional[float] = None,
        mfe_points: Optional[float] = None,
        reflection_tags: Optional[List[str]] = None,
        ticket: Optional[int] = None,
    ) -> Dict[str, Any]:
        """Appends a complete sanitized trade decision record to the JSONL log file with atomic lock."""
        self._rotate_if_needed()

        record: Dict[str, Any] = {
            "symbol": symbol.upper(),
            "decision": decision.upper(),
            "ticket": ticket,
            "timestamp": datetime.now(timezone.utc).isoformat(),
            "fundamental_brief": _sanitize_trajectory_payload(fundamental_brief or {}),
            "specialist_outputs": _sanitize_trajectory_payload(specialist_outputs or {}),
            "debate_verdict": _sanitize_trajectory_payload(debate_verdict or {}),
            "risk_decision": _sanitize_trajectory_payload(risk_decision or {}),
            "execution_details": _sanitize_trajectory_payload(execution_details or {}),
            "pnl_pct": pnl_pct,
            "mae_points": mae_points,
            "mfe_points": mfe_points,
            "reflection_tags": _sanitize_trajectory_payload(reflection_tags or []),
        }

        try:
            with open(self.log_path, "a", encoding="utf-8") as f:
                with file_lock(f):
                    f.write(json.dumps(record) + "\n")
        except Exception as e:
            logger.error(f"Failed to log trade trajectory for {symbol}: {e}")

        return record

    def update_trajectory_outcome(
        self,
        ticket: Optional[int] = None,
        symbol: Optional[str] = None,
        pnl_pct: Optional[float] = None,
        pnl_usd: Optional[float] = None,
        mae_points: Optional[float] = None,
        mfe_points: Optional[float] = None,
        reflection_tags: Optional[List[str]] = None,
    ) -> bool:
        """Updates trade outcome metrics (PnL, MAE, MFE) for an existing trajectory upon closure."""
        if not self.log_path.exists():
            return False

        try:
            with open(self.log_path, "r+", encoding="utf-8") as f:
                with file_lock(f):
                    lines = f.readlines()
                    target_idx = None
                    for i in range(len(lines) - 1, -1, -1):
                        line_str = lines[i].strip()
                        if not line_str:
                            continue
                        try:
                            rec = json.loads(line_str)
                            if ticket is not None and rec.get("ticket") == ticket:
                                target_idx = i
                                break
                            elif ticket is None and symbol and rec.get("symbol") == symbol.upper():
                                target_idx = i
                                break
                        except Exception as exc:
                            logger.debug("Skipping malformed trajectory log line: %s", exc)
                            continue

                    if target_idx is not None:
                        rec = json.loads(lines[target_idx].strip())
                        if pnl_pct is not None:
                            rec["pnl_pct"] = pnl_pct
                        if pnl_usd is not None:
                            rec["pnl_usd"] = pnl_usd
                        if mae_points is not None:
                            rec["mae_points"] = mae_points
                        if mfe_points is not None:
                            rec["mfe_points"] = mfe_points
                        if reflection_tags:
                            current_tags = rec.get("reflection_tags") or []
                            for tag in reflection_tags:
                                if tag not in current_tags:
                                    current_tags.append(tag)
                            rec["reflection_tags"] = current_tags

                        lines[target_idx] = json.dumps(rec) + "\n"
                        f.seek(0)
                        f.writelines(lines)
                        f.truncate()
                        return True

            return False
        except Exception as e:
            logger.error(f"Failed to update trajectory outcome (ticket={ticket}, symbol={symbol}): {e}")
            return False

    def load_recent_trajectories(self, limit: int = 50) -> List[Dict[str, Any]]:
        """Loads most recent N trade trajectories for reflection."""
        if not self.log_path.exists():
            return []

        records: List[Dict[str, Any]] = []
        try:
            with open(self.log_path, "r", encoding="utf-8") as f:
                with file_lock(f):
                    for line in f:
                        line = line.strip()
                        if line:
                            records.append(json.loads(line))
        except Exception as e:
            logger.error(f"Error reading trade trajectories: {e}")

        return records[-limit:]
