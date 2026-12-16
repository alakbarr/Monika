"""Single source of truth (SSOT) for fail-closed local kill-switch sentinels (ESTOP + kill_switch.flag)."""

from __future__ import annotations

from dataclasses import dataclass
from datetime import datetime, timezone
import logging
import os
from pathlib import Path
from typing import Optional

from monika.core import paths as core_paths
from monika.core.security.estop import arm_estop, disarm_estop, is_estop_active

logger = logging.getLogger(__name__)


@dataclass(frozen=True)
class KillSwitchSnapshot:
    """Fail-closed state snapshot across ESTOP and kill_switch.flag sentinels."""

    estop_active: bool
    disk_flag_active: bool
    is_active: bool
    flag_path: Optional[Path] = None
    error: Optional[str] = None


@dataclass(frozen=True)
class DisarmResult:
    """Verification outcome after attempting to clear local kill-switch sentinels."""

    success: bool
    estop_cleared: bool
    disk_flag_cleared: bool
    still_active: bool
    error: Optional[str] = None


class KillSwitchCoordinator:
    """Coordinates durable fsync-backed arming, probing, and post-commit disarming of local sentinels."""

    @staticmethod
    def _resolve_flag_path() -> Path:
        return core_paths.get_data_dir() / "kill_switch.flag"

    @classmethod
    def arm_local_sentinels(
        cls,
        reason: str = "Emergency kill switch",
        actor: str = "operator",
        *,
        fsync: bool = True,
    ) -> tuple[bool, bool]:
        """Atomically arm ESTOP and `kill_switch.flag` with `fsync=True` by default."""
        estop_ok = False
        try:
            arm_estop(reason, actor=actor, fsync=fsync)
            estop_ok = True
        except Exception as exc:
            logger.error("[KillSwitchCoordinator] Failed to arm ESTOP sentinel: %s", exc, exc_info=True)

        disk_ok = False
        tmp_flag: Optional[Path] = None
        try:
            data_dir = core_paths.get_data_dir()
            data_dir.mkdir(parents=True, exist_ok=True)
            flag_path = data_dir / "kill_switch.flag"
            tmp_flag = data_dir / "kill_switch.flag.tmp"
            payload = f"ACTIVATED {datetime.now(timezone.utc).isoformat()} {reason}\n"
            with open(tmp_flag, "w", encoding="utf-8") as fh:
                fh.write(payload)
                fh.flush()
                if fsync:
                    os.fsync(fh.fileno())
            os.replace(tmp_flag, flag_path)
            disk_ok = True
        except Exception as disk_err:
            logger.error("[KillSwitchCoordinator] Failed to write kill_switch.flag: %s", disk_err, exc_info=True)
        finally:
            if tmp_flag is not None and tmp_flag.exists():
                try:
                    tmp_flag.unlink()
                except OSError as cleanup_err:
                    logger.debug("[KillSwitchCoordinator] Temp flag cleanup skipped: %s", cleanup_err)
        return estop_ok, disk_ok

    @classmethod
    def is_local_kill_active(cls) -> KillSwitchSnapshot:
        """Return fail-closed local kill-switch state across ESTOP and `kill_switch.flag`."""
        estop_active = is_estop_active()
        disk_flag_active = False
        flag_path: Optional[Path] = None
        err_msg: Optional[str] = None
        try:
            flag_path = cls._resolve_flag_path()
            disk_flag_active = flag_path.exists()
        except OSError as exc:
            # Fail closed when local filesystem cannot be probed safely
            logger.critical("[KillSwitchCoordinator] OSError probing kill_switch.flag: %s (failing closed)", exc)
            disk_flag_active = True
            err_msg = str(exc)
        return KillSwitchSnapshot(
            estop_active=estop_active,
            disk_flag_active=disk_flag_active,
            is_active=bool(estop_active or disk_flag_active),
            flag_path=flag_path,
            error=err_msg,
        )

    @classmethod
    def disarm_local_sentinels(cls) -> DisarmResult:
        """Clear `kill_switch.flag` and ESTOP sentinels and verify both are absent."""
        disk_cleared = True
        err_msg: Optional[str] = None
        try:
            flag_path = cls._resolve_flag_path()
            if flag_path.exists():
                flag_path.unlink(missing_ok=True)
        except OSError as exc:
            disk_cleared = False
            err_msg = f"Failed removing kill_switch.flag: {exc}"
            logger.error("[KillSwitchCoordinator] Failed removing kill_switch.flag: %s", exc)

        estop_disarm_called = False
        try:
            disarm_estop()
            estop_disarm_called = True
        except Exception as exc:
            err_msg = f"{err_msg}; {exc}" if err_msg else str(exc)
            logger.error("[KillSwitchCoordinator] Failed disarming ESTOP: %s", exc)

        after = cls.is_local_kill_active()
        still_active = after.is_active
        if still_active and err_msg is None:
            err_msg = after.error or "Kill switch sentinel remains active on disk after cleanup attempt."
        return DisarmResult(
            success=bool(disk_cleared and estop_disarm_called and not still_active),
            estop_cleared=not after.estop_active,
            disk_flag_cleared=not after.disk_flag_active,
            still_active=still_active,
            error=err_msg,
        )


__all__ = [
    "DisarmResult",
    "KillSwitchCoordinator",
    "KillSwitchSnapshot",
]
