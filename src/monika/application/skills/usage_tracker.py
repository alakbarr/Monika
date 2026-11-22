"""
Skill usage telemetry tracking (.usage.json ledger).
"""

from contextlib import contextmanager
from datetime import datetime, timezone
import json
import logging
from pathlib import Path
import sys
import threading
import time
from typing import Any, Dict, Iterator, Optional, Union

logger = logging.getLogger("TradingAgent.Skills.UsageTracker")

_USAGE_THREAD_LOCK = threading.Lock()


@contextmanager
def _usage_file_lock(usage_file: Path) -> Iterator[None]:
    """Serialize read-modify-write updates across threads and concurrent processes."""
    lock_path = usage_file.with_suffix(usage_file.suffix + ".lock")
    lock_path.parent.mkdir(parents=True, exist_ok=True)
    with _USAGE_THREAD_LOCK:
        acquired = False
        fh = None
        try:
            fh = open(lock_path, "a+", encoding="utf-8")
            deadline = time.monotonic() + 2.0
            while True:
                try:
                    if hasattr(fh, "fileno"):
                        if sys.platform == "win32":
                            import msvcrt

                            msvcrt.locking(fh.fileno(), msvcrt.LK_NBLCK, 1)
                        else:
                            import fcntl

                            fcntl.flock(fh.fileno(), fcntl.LOCK_EX | fcntl.LOCK_NB)
                    acquired = True
                    break
                except OSError:
                    if time.monotonic() >= deadline:
                        break
                    time.sleep(0.01)
            yield
        finally:
            if fh is not None:
                if acquired:
                    try:
                        if sys.platform == "win32":
                            import msvcrt

                            fh.seek(0)
                            msvcrt.locking(fh.fileno(), msvcrt.LK_UNLCK, 1)
                        else:
                            import fcntl

                            fcntl.flock(fh.fileno(), fcntl.LOCK_UN)
                    except OSError:
                        logging.getLogger("monika.suppressed").debug("suppressed")
                fh.close()


class SkillUsageTracker:
    """Maintains lightweight execution and inspection telemetry alongside skill files."""

    @staticmethod
    def _get_usage_file(skill_path: Union[str, Path]) -> Path:
        from monika.core.paths import get_runtime_skills_dir, get_static_skills_dir

        target = Path(skill_path).resolve()
        static_root = get_static_skills_dir().resolve()
        try:
            is_skills_tree = ("skills" in target.parts) or target.is_relative_to(static_root)
        except Exception:
            is_skills_tree = "skills" in target.parts

        if is_skills_tree:
            name_part = target.parent.name if target.name == "SKILL.md" else target.stem
            cat_part = target.parent.parent.name if target.name == "SKILL.md" else target.parent.name
            safe_key = f"{cat_part}__{name_part}".strip("_")
            telemetry_dir = get_runtime_skills_dir() / "telemetry"
            telemetry_dir.mkdir(parents=True, exist_ok=True)
            return telemetry_dir / f"{safe_key}.usage.json"

        # Adjacent to target for hermetic isolation in tests / custom directories
        if target.is_dir():
            return target / ".usage.json"
        if target.name == "SKILL.md":
            return target.parent / ".usage.json"
        return target.parent / f"{target.stem}.usage.json"

    @classmethod
    def load(cls, skill_path: Union[str, Path]) -> Dict[str, Any]:
        """Loads usage telemetry from .usage.json file."""
        uf = cls._get_usage_file(skill_path)
        if uf.exists():
            try:
                return json.loads(uf.read_text(encoding="utf-8"))
            except Exception as e:
                logger.debug(f"Failed to read usage json {uf}: {e}")
        return {
            "created_at": datetime.now(timezone.utc).isoformat(),
            "use_count": 0,
            "view_count": 0,
            "last_used_at": None,
        }

    @classmethod
    def save(cls, skill_path: Union[str, Path], data: Dict[str, Any]) -> None:
        """Saves usage telemetry to .usage.json file."""
        uf = cls._get_usage_file(skill_path)
        try:
            from monika.core.paths import atomic_write_text

            atomic_write_text(uf, json.dumps(data, indent=2), encoding="utf-8")
        except Exception as e:
            logger.debug(f"Failed to write usage json {uf}: {e}")

    @classmethod
    def record_use(cls, skill_path: Union[str, Path]) -> None:
        """Records an active execution/invocation of a skill under lock."""
        uf = cls._get_usage_file(skill_path)
        with _usage_file_lock(uf):
            data = cls.load(skill_path)
            data["use_count"] = int(data.get("use_count", 0)) + 1
            data["last_used_at"] = datetime.now(timezone.utc).isoformat()
            cls.save(skill_path, data)

    @classmethod
    def record_view(cls, skill_path: Union[str, Path]) -> None:
        """Records an inspection/load of a skill into context under lock."""
        uf = cls._get_usage_file(skill_path)
        with _usage_file_lock(uf):
            data = cls.load(skill_path)
            data["view_count"] = int(data.get("view_count", 0)) + 1
            cls.save(skill_path, data)
