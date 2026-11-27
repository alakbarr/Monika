# ==============================================================================
# File: application/benchmark/task_specs/base.py
# ==============================================================================

"""
Base data classes and common helpers for benchmark task specifications.
"""

from __future__ import annotations

import logging
from dataclasses import dataclass, field
from typing import TYPE_CHECKING, Any, Awaitable, Callable, Optional

if TYPE_CHECKING:
    from ..db_access import BenchmarkToolExecutor

logger = logging.getLogger("Benchmark.TaskSpecs")


@dataclass
class BenchmarkCase:
    context_key: str
    category: str
    system_prompt: str = ""
    user_prompt: str = ""
    schema: Optional[dict[str, Any]] = None
    tools: Optional[list[Any]] = None
    stage_name: str = ""
    history: Optional[list[Any]] = None
    role_kwargs: dict[str, Any] = field(default_factory=dict)
    custom_fn: Optional[Callable[..., Any]] = None
    custom_args: tuple[Any, ...] = ()
    context_summary: str = ""  # yang dilihat judge sebagai "context yang diberikan"
    state: Optional[dict[str, Any]] = None
    questions: Optional[list[Any]] = None
    expected_answers: Optional[dict[str, Any]] = None
    latency_target_ms: float = 100.0
    fixture_data: Optional[dict[str, Any]] = None

    def __post_init__(self) -> None:
        if self.role_kwargs is None:
            self.role_kwargs = {}


@dataclass
class TaskSpec:
    task_id: str
    category: str
    mode: str  # "agent" | "json" | "text" | "chat" | "custom" | "decision_model"
    build_case: Callable[[Any, dict[str, Any], Any], Awaitable[BenchmarkCase]]


def _sym(settings: dict[str, Any]) -> str:
    return settings.get("_benchmark_symbol") or settings.get("trading", {}).get("asset_universe", ["EURUSD"])[0]
