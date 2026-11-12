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
import time
from datetime import datetime, timezone
from pathlib import Path
from typing import Any, Callable, Optional

logger = logging.getLogger("TradingAgent.Heartbeat")

import platform


# MT5 uses the Common folder for file sharing between EA and Python
# Default location: C:\Users\<user>\AppData\Roaming\MetaQuotes\Terminal\Common\Files\
def _get_default_mt5_common():
    if platform.system() == "Windows":
        return os.path.expandvars(r"%APPDATA%\MetaQuotes\Terminal\Common\Files")
    else:
        # Linux/VPS: path bisa dikonfigurasi via env var
        return os.getenv("MT5_COMMON_FILES_PATH", "/tmp/mt5_common")


_DEFAULT_MT5_COMMON = _get_default_mt5_common()

HEARTBEAT_FILENAME = "ai_agent_heartbeat.txt"
LEGACY_HEARTBEAT_FILENAME = "claude_agent_heartbeat.txt"
EA_HEARTBEAT_FILENAME = "ea_heartbeat.txt"
HEARTBEAT_INTERVAL_SECONDS = 20  # Write every 20s (EA timeout is 10min)
EA_STALE_THRESHOLD_SECONDS = 240  # Alert if EA heartbeat is >4min old


class HeartbeatManager:
    """
    Mengelola file heartbeat dari Python ke EA.
    Berjalan sebagai background task untuk terus memperbarui timestamp.
    """

    def __init__(self, mt5_common_path: Optional[str] = None):
        self.common_path = Path(mt5_common_path or _DEFAULT_MT5_COMMON)
        self.heartbeat_file = self.common_path / HEARTBEAT_FILENAME
        self.legacy_heartbeat_file = self.common_path / LEGACY_HEARTBEAT_FILENAME
        self.ea_heartbeat_file = self.common_path / EA_HEARTBEAT_FILENAME
        self._running = False
        self._stop_event = asyncio.Event()
        self._consecutive_write_failures = 0

    def get_common_path(self) -> str:
        """Return path to MT5 common files directory as string."""
        return str(self.common_path)

    async def run_forever(self) -> None:
        """Tulis heartbeat setiap HEARTBEAT_INTERVAL_SECONDS terus-menerus."""
        self._running = True
        self._stop_event.clear()
        logger.info(f"Heartbeat writer started. Writing to: {self.heartbeat_file} every {HEARTBEAT_INTERVAL_SECONDS}s")
        while self._running and not self._stop_event.is_set():
            await asyncio.to_thread(self._write_heartbeat)
            try:
                await asyncio.wait_for(self._stop_event.wait(), timeout=HEARTBEAT_INTERVAL_SECONDS)
            except asyncio.TimeoutError:
                pass

    def stop(self) -> None:
        self._running = False
        self._stop_event.set()

    def _write_heartbeat_sync(self, payload_str: str) -> None:
        """Internal synchronous helper to write heartbeat file atomics."""
        self.common_path.mkdir(parents=True, exist_ok=True)
        for hb_file in (self.heartbeat_file, self.legacy_heartbeat_file):
            tmp_file = hb_file.with_name(f"{hb_file.name}.tmp")
            for attempt in range(5):
                try:
                    tmp_file.write_text(payload_str, encoding="utf-8")
                    os.replace(tmp_file, hb_file)
                    break
                except PermissionError, OSError:
                    if attempt < 4:
                        time.sleep(0.5)
                    else:
                        raise
                finally:
                    if tmp_file.exists():
                        try:
                            tmp_file.unlink()
                        except OSError:
                            pass

    def _write_heartbeat(self) -> None:
        """Tulis timestamp Unix saat ini ke file heartbeat (universal dan legacy untuk kompatibilitas)."""
        try:
            ts = int(time.time())
            self._write_heartbeat_sync(str(ts))
            self._consecutive_write_failures = 0
            logger.debug(f"Heartbeat written: {ts}")
        except Exception as e:
            self._consecutive_write_failures += 1
            logger.error(f"Failed to write heartbeat ({self._consecutive_write_failures}): {e}")
            if self._consecutive_write_failures >= 3:
                logger.critical(
                    f"CRITICAL: Python heartbeat writer failed {self._consecutive_write_failures} consecutive times; "
                    f"arming ESTOP and halting heartbeat loop: {e}"
                )
                try:
                    from monika.application.agent.estop import arm_estop

                    arm_estop(f"Heartbeat writer failed {self._consecutive_write_failures}x: {e}")
                except Exception:
                    pass
                try:
                    from monika.core.primitives.event_bus import CircuitBreakerEvent, get_event_bus

                    get_event_bus().publish_nowait(
                        CircuitBreakerEvent(
                            component="Python_Heartbeat_Writer", is_active=True, reason=f"Heartbeat write failed: {e}"
                        )
                    )
                except Exception:
                    pass
                self.stop()

    def check_ea_alive(self, stale_threshold_seconds: Optional[float] = None) -> tuple[bool, int]:
        """Periksa apakah EA baru-baru ini menulis file heartbeat-nya (EA masih aktif)."""
        try:
            if not self.ea_heartbeat_file.exists():
                return False, -1

            # Baca file heartbeat EA (support UTF-8 dan UTF-16LE fallback dengan retry jika kosong akibat race truncating)
            content = ""
            for read_attempt in range(3):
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
                return False, -1

            ea_ts = int(content)
            stale = int(time.time()) - ea_ts

            threshold = stale_threshold_seconds if stale_threshold_seconds is not None else EA_STALE_THRESHOLD_SECONDS
            if stale > threshold:
                logger.warning(f"EA heartbeat stale: {stale}s old (threshold={threshold}s)")
                return False, stale

            return True, stale
        except Exception as e:
            logger.debug(f"EA heartbeat check error: {e}")
            return False, -1

    _watchdog_factory: Optional[Callable[..., Any]] = None

    @classmethod
    def set_watchdog_factory(cls, factory: Callable[..., Any]) -> None:
        cls._watchdog_factory = factory

    def get_watchdog(self, check_interval_seconds: float = 15.0) -> Any:
        """PR-16: Returns an active EAWatchdog instance bound to this manager."""
        if self._watchdog_factory is None:
            import importlib

            try:
                importlib.import_module("monika.infrastructure.brokers.ea_bridge.watchdog")
            except ImportError:
                pass

        if self._watchdog_factory is not None:
            return self._watchdog_factory(
                heartbeat_manager=self,
                check_interval_seconds=check_interval_seconds,
            )
        raise RuntimeError("Watchdog factory not registered. Import EAWatchdog first.")


# Canonical backward compatibility alias
HeartbeatWriter = HeartbeatManager
