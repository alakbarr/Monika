# ==============================================================================
# File: execution/ea_bridge/heartbeat_writer.py
# ==============================================================================

"""
Heartbeat Writer — Menjaga dead-man's switch EA tetap terpenuhi.

Sesuai spesifikasi §10: Backend Python secara periodik menulis file heartbeat
yang dibaca oleh EA MT5. Jika file heartbeat usang (> 240 detik), EA akan menutup
semua posisi sebagai pengamanan darurat.

Modul ini berjalan sebagai task background asyncio.
"""

import asyncio
import logging
import os
import platform
import time
from pathlib import Path
from typing import Any, Callable, Mapping, Optional

from monika.core.paths import atomic_write_text, get_data_dir

logger = logging.getLogger("TradingAgent.Heartbeat")


def parse_ea_heartbeat_payload(content: str) -> tuple[int, Optional[int]]:
    """Parse `<unix_ts>` or `<unix_ts>|magic=<int>` payload from `ea_heartbeat.txt`."""
    cleaned = content.replace("\x00", "").strip()
    if not cleaned:
        raise ValueError("Empty EA heartbeat payload")
    parts = [part.strip() for part in cleaned.split("|") if part.strip()]
    ea_ts = int(parts[0])
    ea_magic: Optional[int] = None
    for part in parts[1:]:
        if part.startswith("magic="):
            ea_magic = int(part.split("=", 1)[1].strip())
    return ea_ts, ea_magic


def _extract_expected_magic(settings: Optional[Mapping[str, Any]]) -> Optional[int]:
    if not isinstance(settings, Mapping):
        return None
    from monika.core.config.settings import resolve_mt5_config

    mt5_cfg = resolve_mt5_config(settings)
    raw_magic = mt5_cfg.get("magic_number") if mt5_cfg.get("magic_number") is not None else mt5_cfg.get("magic")
    if raw_magic is None or isinstance(raw_magic, bool):
        return None
    return int(raw_magic)


# MT5 uses the Common folder for file sharing between EA and Python
# Default location: C:\Users\<user>\AppData\Roaming\MetaQuotes\Terminal\Common\Files\
def _get_default_mt5_common() -> str:
    if platform.system() == "Windows":
        return os.path.expandvars(r"%APPDATA%\MetaQuotes\Terminal\Common\Files")
    return os.getenv("MT5_COMMON_FILES_PATH", str(get_data_dir() / "mt5_common"))


_DEFAULT_MT5_COMMON = _get_default_mt5_common()

HEARTBEAT_FILENAME = "ai_agent_heartbeat.txt"
EA_HEARTBEAT_FILENAME = "ea_heartbeat.txt"
HEARTBEAT_INTERVAL_SECONDS = 15  # Uniform 15s heartbeat write/poll cadence (EA timeout is 240s)
EA_STALE_THRESHOLD_SECONDS = 240  # Alert if EA heartbeat is >4min old


class HeartbeatManager:
    """
    Mengelola file heartbeat dari Python ke EA.
    Berjalan sebagai background task untuk terus memperbarui timestamp.
    """

    def __init__(
        self,
        mt5_common_path: Optional[str] = None,
        expected_magic: Optional[int] = None,
        settings: Optional[Mapping[str, Any]] = None,
    ):
        self.common_path = Path(mt5_common_path or _DEFAULT_MT5_COMMON)
        self.heartbeat_file = self.common_path / HEARTBEAT_FILENAME
        self.ea_heartbeat_file = self.common_path / EA_HEARTBEAT_FILENAME
        self._running = False
        self._stop_event = asyncio.Event()
        self._loop: Optional[asyncio.AbstractEventLoop] = None
        self._consecutive_write_failures = 0
        self.expected_magic: Optional[int] = (
            int(expected_magic) if expected_magic is not None else _extract_expected_magic(settings)
        )
        self.last_ea_magic: Optional[int] = None
        self.last_failure_reason: Optional[str] = None
        self._last_stale_warn_mono: float = 0.0

    def get_common_path(self) -> str:
        """Return path to MT5 common files directory as string."""
        return str(self.common_path)

    async def run_forever(self) -> None:
        """Tulis heartbeat setiap HEARTBEAT_INTERVAL_SECONDS terus-menerus."""
        self._loop = asyncio.get_running_loop()
        self._running = True
        self._stop_event.clear()
        logger.info(f"Heartbeat writer started. Writing to: {self.heartbeat_file} every {HEARTBEAT_INTERVAL_SECONDS}s")
        while self._running and not self._stop_event.is_set():
            await asyncio.to_thread(self._write_heartbeat)
            try:
                await asyncio.wait_for(self._stop_event.wait(), timeout=HEARTBEAT_INTERVAL_SECONDS)
            except asyncio.TimeoutError:
                logger.debug("[Heartbeat] Beat interval elapsed.")

    def _dispatch_to_loop(self, callback: Callable[[], Any]) -> None:
        loop = self._loop
        if loop is not None and not loop.is_closed():
            try:
                running_loop = asyncio.get_running_loop()
            except RuntimeError:
                running_loop = None
            if running_loop is not loop:
                loop.call_soon_threadsafe(callback)
                return
        callback()

    def stop(self) -> None:
        self._running = False
        self._dispatch_to_loop(self._stop_event.set)

    def _write_heartbeat_sync(self, payload_str: str) -> None:
        """Internal synchronous helper to write heartbeat file atomically."""
        self.common_path.mkdir(parents=True, exist_ok=True)
        atomic_write_text(self.heartbeat_file, payload_str)

    def _publish_write_failure_event(self, err_msg: str) -> None:
        try:
            from monika.core.primitives.event_bus import CircuitBreakerEvent, get_event_bus

            get_event_bus().publish_nowait(
                CircuitBreakerEvent(
                    component="Python_Heartbeat_Writer",
                    is_active=True,
                    reason=f"Heartbeat write failed: {err_msg}",
                )
            )
        except Exception as exc:
            logger.debug("[Heartbeat] Publishing write failure event skipped: %s", exc)

    def _write_heartbeat(self) -> None:
        """Tulis timestamp Unix saat ini ke file heartbeat EA bridge."""
        try:
            ts = int(time.time())
            self._write_heartbeat_sync(str(ts))
            self._consecutive_write_failures = 0
            logger.debug(f"Heartbeat written: {ts}")
        except Exception as e:
            self._consecutive_write_failures += 1
            logger.error(f"Failed to write heartbeat ({self._consecutive_write_failures}): {e}")
            if self._consecutive_write_failures >= 3:
                err_msg = str(e)
                logger.critical(
                    f"CRITICAL: Python heartbeat writer failed {self._consecutive_write_failures} consecutive times; "
                    f"arming ESTOP and halting heartbeat loop: {err_msg}"
                )
                try:
                    from monika.core.security.estop import arm_estop

                    arm_estop(f"Heartbeat writer failed {self._consecutive_write_failures}x: {err_msg}")
                except Exception as exc:
                    logger.error("[Heartbeat] Failed arming ESTOP after write failures: %s", exc)
                self._dispatch_to_loop(lambda msg=err_msg: self._publish_write_failure_event(msg))
                self.stop()

    def check_ea_alive(
        self,
        stale_threshold_seconds: Optional[float] = None,
        expected_magic: Optional[int] = None,
    ) -> tuple[bool, int]:
        """Periksa apakah EA baru-baru ini menulis file heartbeat-nya (EA masih aktif)."""
        self.last_ea_magic = None
        self.last_failure_reason = None
        try:
            if not self.ea_heartbeat_file.exists():
                self.last_failure_reason = "EA heartbeat file missing"
                return False, -1

            # Baca file heartbeat EA (support UTF-8 dan UTF-16LE fallback dengan retry jika kosong akibat race truncating)
            content = ""
            for _read_attempt in range(3):
                try:
                    content = self.ea_heartbeat_file.read_text(encoding="utf-8").strip()
                except Exception:
                    try:
                        content = self.ea_heartbeat_file.read_text(encoding="utf-16le").strip()
                    except Exception:
                        content = ""

                content = content.replace("\x00", "").strip()
                if content:
                    break
                time.sleep(0.05)

            if not content:
                self.last_failure_reason = "EA heartbeat file empty"
                return False, -1

            ea_ts, ea_magic = parse_ea_heartbeat_payload(content)
            self.last_ea_magic = ea_magic
            stale = int(time.time()) - ea_ts
            if stale < -30:
                reason = f"EA heartbeat clock skewed into future ({stale}s)"
                self.last_failure_reason = reason
                logger.warning(f"{reason}; failing closed")
                return False, stale

            target_magic = int(expected_magic) if expected_magic is not None else self.expected_magic
            if target_magic is not None and ea_magic is not None and ea_magic != target_magic:
                reason = f"EA magic number mismatch: expected={target_magic}, reported={ea_magic}"
                self.last_failure_reason = reason
                logger.error(reason)
                return False, stale

            threshold = stale_threshold_seconds if stale_threshold_seconds is not None else EA_STALE_THRESHOLD_SECONDS
            if stale > threshold:
                reason = f"EA heartbeat stale ({stale}s > {threshold}s)"
                self.last_failure_reason = reason
                now_mono = time.monotonic()
                if self._last_stale_warn_mono == 0.0 or (now_mono - self._last_stale_warn_mono) >= 60.0:
                    self._last_stale_warn_mono = now_mono
                    logger.warning(f"EA heartbeat stale: {stale}s old (threshold={threshold}s)")
                else:
                    logger.debug(f"EA heartbeat stale: {stale}s old (threshold={threshold}s)")
                return False, stale

            self._last_stale_warn_mono = 0.0
            return True, stale
        except Exception as e:
            self.last_failure_reason = f"EA heartbeat parse error: {e}"
            logger.debug(f"EA heartbeat check error: {e}")
            return False, -1

    _watchdog_factory: Optional[Callable[..., Any]] = None

    @classmethod
    def set_watchdog_factory(cls, factory: Callable[..., Any]) -> None:
        cls._watchdog_factory = factory

    def get_watchdog(self, check_interval_seconds: float = 15.0) -> Any:
        """PR-16: Returns an active EAWatchdog instance bound to this manager."""
        if self._watchdog_factory is None:
            try:
                import monika.infrastructure.brokers.ea_bridge.watchdog as _ea_watchdog

                _ = _ea_watchdog
            except ImportError as exc:
                logger.debug("[Heartbeat] Optional EA watchdog import skipped: %s", exc)

        if self._watchdog_factory is not None:
            return self._watchdog_factory(
                heartbeat_manager=self,
                check_interval_seconds=check_interval_seconds,
            )
        raise RuntimeError("Watchdog factory not registered. Import EAWatchdog first.")


# Canonical backward compatibility alias
HeartbeatWriter = HeartbeatManager
