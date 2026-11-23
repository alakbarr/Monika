import time
import pytest
from monika.application.agent.monitors.startup_watchdog import StartupWatchdog


import monika.application.agent.monitors.startup_watchdog as sw_mod
from monika.application.agent.monitors.startup_watchdog import StartupWatchdog


def test_watchdog_rearm_extends_deadline(monkeypatch):
    """Verify that calling start() again updates the deadline even if already started."""
    now = [1000.0]
    monkeypatch.setattr(sw_mod.time, "time", lambda: now[0])
    watchdog = StartupWatchdog(timeout_seconds=5)
    watchdog.start()
    initial_deadline = watchdog._deadline

    now[0] += 1.0
    # Re-invoking start() with or without timeout_seconds should extend deadline
    watchdog.start(timeout_seconds=10)
    assert watchdog._deadline > initial_deadline
    assert watchdog._timeout == 10

    watchdog.mark_complete()


def test_watchdog_report_progress_extends_deadline():
    """Verify report_progress extends lease and updates phase."""
    watchdog = StartupWatchdog(timeout_seconds=2)
    watchdog.start()

    watchdog.report_progress("test_phase", lease_seconds=30.0)
    assert watchdog._current_phase == "test_phase"
    assert watchdog._deadline >= time.time() + 25.0

    watchdog.mark_complete()
