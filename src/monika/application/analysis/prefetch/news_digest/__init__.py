# ==============================================================================
# File: application/analysis/prefetch/news_digest/__init__.py
# ==============================================================================

"""
Modular package for news digest preprocessing and aggregation.
"""

from __future__ import annotations

from monika.application.analysis.prefetch.news_digest.base import (
    _NewsDigestBase,
    logger,
)
from monika.application.analysis.prefetch.news_digest.constants import (
    CLASSIFICATION_FEW_SHOT_EXAMPLES,
    DIGEST_CONSISTENCY_SCHEMA,
    NEWS_CLASSIFICATION_SCHEMA,
    NON_BREAKING_TITLE_PATTERN,
    SENTIMENT_TAXONOMY,
    _FINANCIAL_SHORT_TOKENS,
    _NUMERIC_TOKEN_PATTERN,
    _POLARITY_GROUPS,
    _SENTIMENT_SET,
    _STRUCTURAL_NUMBERS,
)
from monika.application.analysis.prefetch.news_digest.helpers import (
    _deduplicate_items_by_title,
    _detect_digest_section_defect,
    _extract_numeric_claims,
    _flag_ungrounded_numbers,
    _format_news_item_for_prompt,
    _get_polarity_group,
    _has_cot_or_prompt_leakage,
    _is_zero_based_series,
    _jaccard_title_similarity,
    _keyword_fallback_classify,
    _normalize_contradictions,
    _normalize_num_variants,
    _resolve_item_index,
    _sanitize_ungrounded_tokens,
)
from monika.application.analysis.prefetch.news_digest.summaries import (
    generate_deterministic_currency_summary,
    generate_deterministic_macro_summary,
    get_classification_health_report,
)
from monika.application.analysis.prefetch.news_digest.macro_context import MacroContextComponent
from monika.application.analysis.prefetch.news_digest.verification import NewsClassificationVerificationComponent
from monika.application.analysis.prefetch.news_digest.classification import NewsClassificationComponent
from monika.application.analysis.prefetch.news_digest.generation import NewsDigestGenerationComponent
from monika.application.analysis.prefetch.news_digest.processor import NewsDigestProcessor

__all__ = [
    "CLASSIFICATION_FEW_SHOT_EXAMPLES",
    "DIGEST_CONSISTENCY_SCHEMA",
    "MacroContextComponent",
    "MacroContextMixin",
    "NEWS_CLASSIFICATION_SCHEMA",
    "NON_BREAKING_TITLE_PATTERN",
    "NewsClassificationComponent",
    "NewsClassificationMixin",
    "NewsClassificationVerificationComponent",
    "NewsClassificationVerificationMixin",
    "NewsDigestGenerationComponent",
    "NewsDigestGenerationMixin",
    "NewsDigestProcessor",
    "SENTIMENT_TAXONOMY",
    "_FINANCIAL_SHORT_TOKENS",
    "_NUMERIC_TOKEN_PATTERN",
    "_NewsDigestBase",
    "_NewsDigestMixinBase",
    "_POLARITY_GROUPS",
    "_SENTIMENT_SET",
    "_STRUCTURAL_NUMBERS",
    "_deduplicate_items_by_title",
    "_detect_digest_section_defect",
    "_extract_numeric_claims",
    "_flag_ungrounded_numbers",
    "_format_news_item_for_prompt",
    "_get_polarity_group",
    "_has_cot_or_prompt_leakage",
    "_is_zero_based_series",
    "_jaccard_title_similarity",
    "_keyword_fallback_classify",
    "_normalize_contradictions",
    "_normalize_num_variants",
    "_resolve_item_index",
    "_sanitize_ungrounded_tokens",
    "generate_deterministic_currency_summary",
    "generate_deterministic_macro_summary",
    "get_classification_health_report",
    "logger",
]

MacroContextMixin = MacroContextComponent
NewsClassificationMixin = NewsClassificationComponent
NewsClassificationVerificationMixin = NewsClassificationVerificationComponent
NewsDigestGenerationMixin = NewsDigestGenerationComponent
_NewsDigestMixinBase = _NewsDigestBase
