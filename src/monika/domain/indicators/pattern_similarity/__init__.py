# ==============================================================================
# File: indicators/pattern_similarity/__init__.py
# Pure Domain Pattern Similarity Quantitative Math Exports
# ==============================================================================

"""
Pure Domain Pattern Similarity Math Engine.

Contains data models, Z-score/return normalization, vectorized DTW/Euclidean
similarity scanning, and forward outcome statistics. Async orchestration,
database ports, and LLM verification live in
``monika.application.services.pattern_similarity``.
"""

from __future__ import annotations

from .models import (
    ContextAnnotation,
    ContextVerdict,
    MarketContext,
    MultiTimeframeScreeningResult,
    OutcomeStatistics,
    PatternMatch,
    PatternOutcome,
    SingleTimeframeResult,
)
from .normalizer import PriceNormalizer
from .outcome_analyzer import OutcomeAnalyzer
from .scanner import SimilarityScanner

__all__ = [
    "ContextAnnotation",
    "ContextVerdict",
    "MarketContext",
    "MultiTimeframeScreeningResult",
    "OutcomeAnalyzer",
    "OutcomeStatistics",
    "PatternMatch",
    "PatternOutcome",
    "PriceNormalizer",
    "SimilarityScanner",
    "SingleTimeframeResult",
]
