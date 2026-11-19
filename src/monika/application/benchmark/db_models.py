# ==============================================================================
# File: application/benchmark/db_models.py
# ==============================================================================

"""
Backward-compatible application re-export for benchmark ORM models.

Canonical definitions live in
:mod:`monika.infrastructure.database.domain_models.benchmark`.
"""

from __future__ import annotations

from monika.infrastructure.database.domain_models.benchmark import (
    BenchmarkResult,
    BenchmarkRun,
    _now,
)
from monika.infrastructure.database.models import Base

__all__ = ["Base", "BenchmarkResult", "BenchmarkRun", "_now"]
