"""Data models and tool-name helper for dynamic subagent spawning."""

from dataclasses import dataclass, field
from typing import Any, Dict, List, Optional


def _extract_tool_name(tool_obj: Any) -> str:
    if isinstance(tool_obj, dict):
        fn = tool_obj.get("function")
        if isinstance(fn, dict) and fn.get("name"):
            return str(fn["name"])
        return str(tool_obj.get("name") or "")
    return str(getattr(tool_obj, "name", "") or "")


@dataclass
class SubagentSpec:
    """Specification for an ad-hoc subagent worker."""

    worker_id: str
    role: str
    system_prompt: str
    query: str
    tools: List[Dict[str, Any]] = field(default_factory=list)
    task_role: str = "deep_research"
    timeout_seconds: Optional[float] = None
    max_distilled_tokens: int = 1500
    tool_executor: Optional[Any] = None
    metadata: Dict[str, Any] = field(default_factory=dict)
    spawn_depth: int = 0
    can_spawn: bool = True
    coordinator: Optional[Any] = None
    parent_session_id: Optional[str] = None
    allow_broker_write: bool = False
    max_turns: int = 15
    domain_profile: Optional[str] = None
    fork_parent_context: bool = False
    parent_messages: Optional[List[Dict[str, Any]]] = None
    model_tier: str = "auto"
    _timeout_explicit: bool = field(init=False, repr=False, default=False)

    def __post_init__(self) -> None:
        if self.timeout_seconds is None:
            self.timeout_seconds = 360.0
            self._timeout_explicit = False
        else:
            self.timeout_seconds = float(self.timeout_seconds)
            self._timeout_explicit = True


@dataclass
class SubagentResult:
    """Standardized result returned by a SubagentWorker."""

    worker_id: str
    role: str
    success: bool
    content: str
    input_tokens: int = 0
    output_tokens: int = 0
    tool_calls_made: int = 0
    elapsed_seconds: float = 0.0
    cost_usd: float = 0.0
    error: Optional[str] = None
    raw_result: Optional[Dict[str, Any]] = None
