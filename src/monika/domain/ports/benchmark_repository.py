"""Domain port for benchmark runs, tasks, and evaluation results persistence."""

from __future__ import annotations

from datetime import datetime
from typing import Any, Dict, List, Optional, Protocol, runtime_checkable


@runtime_checkable
class BenchmarkRepositoryPort(Protocol):
    """Pure domain port replacing direct benchmark/db_models.py SQLAlchemy usage."""

    async def create_benchmark_run(self, payload: Dict[str, Any]) -> str: ...

    async def update_benchmark_run(self, run_id: str, updates: Dict[str, Any]) -> None: ...

    async def get_benchmark_run(self, run_id: str, as_of: Optional[datetime] = None) -> Optional[Dict[str, Any]]: ...

    async def list_benchmark_runs(self, limit: int = 20, as_of: Optional[datetime] = None) -> List[Dict[str, Any]]: ...

    async def save_benchmark_result(self, payload: Dict[str, Any]) -> None: ...

    async def get_benchmark_results(self, run_id: str, as_of: Optional[datetime] = None) -> List[Dict[str, Any]]: ...


_BENCHMARK_REPO_PORT_FACTORY: Any = None


def register_benchmark_repository_port_factory(factory: Any) -> None:
    global _BENCHMARK_REPO_PORT_FACTORY
    _BENCHMARK_REPO_PORT_FACTORY = factory


def get_benchmark_repository_port(session: Any = None) -> Optional[BenchmarkRepositoryPort]:
    if _BENCHMARK_REPO_PORT_FACTORY is None:
        return None
    return _BENCHMARK_REPO_PORT_FACTORY(session)
