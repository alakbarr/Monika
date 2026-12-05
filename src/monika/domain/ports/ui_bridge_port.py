# ==============================================================================
# File: domain/ports/ui_bridge_port.py
# ==============================================================================

"""Pure Domain Port for structured AI-to-Dashboard UI control (`ui_bridge`)."""

from __future__ import annotations

from dataclasses import dataclass, field
from typing import Literal, Mapping, Optional, Protocol, runtime_checkable


@dataclass(frozen=True)
class UiBridgeCommandResult:
    """Typed outcome of a structured UI control command or preference query."""

    ok: bool
    command: str
    mode: Literal["live_realtime", "headless_persisted", "failed"]
    clients_notified: int = 0
    persisted: bool = False
    ui_state: dict[str, object] = field(default_factory=dict)
    error: Optional[str] = None


@runtime_checkable
class UiBridgePort(Protocol):
    """Domain gateway port dispatching validated UI commands with headless persistence."""

    async def execute_command(
        self,
        *,
        action: str,
        payload: Mapping[str, object],
    ) -> UiBridgeCommandResult:
        """Execute an allowlisted UI command against connected dashboard clients or persisted state."""
        ...

    async def get_current_preferences(self) -> dict[str, object]:
        """Return currently active/persisted dashboard UI preferences."""
        ...


__all__ = [
    "UiBridgeCommandResult",
    "UiBridgePort",
]
