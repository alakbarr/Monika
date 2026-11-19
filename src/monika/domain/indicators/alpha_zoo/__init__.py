# ==============================================================================
# File: indicators/alpha_zoo/__init__.py
# Monika Quantitative Factor Zoo Package
# ==============================================================================

"""
Monika Quantitative Alpha Zoo Package.

Exports the thread-safe lazy FactorRegistry, schema metadata, and pure domain
VectorFactorEngine (zero eager module bloat or Domain filesystem I/O).
"""

from __future__ import annotations

from monika.domain.indicators.alpha_zoo.meta import AlphaCategory, AlphaDirection, AlphaMeta
from monika.domain.indicators.alpha_zoo.registry import FactorRegistry, RegistryError, load_alpha_meta_from_py
from monika.domain.indicators.alpha_zoo.vector_factor_engine import (
    FactorSignal,
    VectorFactorEngine,
    VectorFactorResult,
    get_vector_factor_engine,
)

__all__ = [
    "AlphaCategory",
    "AlphaDirection",
    "AlphaMeta",
    "FactorRegistry",
    "FactorSignal",
    "RegistryError",
    "VectorFactorEngine",
    "VectorFactorResult",
    "get_vector_factor_engine",
    "load_alpha_meta_from_py",
]
