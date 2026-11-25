"""Risk-domain primitives shared by the domain and application layers."""

from monika.core.risk.quant_scorecard import (
    AI_DISCRETIONARY_SLOT,
    QUANT_SCORECARD_KEY,
    QUANT_SCORECARD_VERSION,
    attach_quant_scorecard,
    build_quant_scorecard,
    evaluate_analysis_scorecard,
    extract_confluence_factors,
    extract_quant_scorecard,
    is_ai_discretionary_source,
    is_concordant_source,
    is_quantitative_source,
    resolve_effective_strategy_slot,
    validate_quant_scorecard,
)
from monika.core.risk.trailing_math import (
    AI_R_RATCHET_MODE,
    AI_R_RATCHET_OVERRIDE,
    R_TRAILING_MODES,
    compute_r_ratchet_stop,
    parse_trailing_override,
)

__all__ = [
    "AI_DISCRETIONARY_SLOT",
    "AI_R_RATCHET_MODE",
    "AI_R_RATCHET_OVERRIDE",
    "QUANT_SCORECARD_KEY",
    "QUANT_SCORECARD_VERSION",
    "R_TRAILING_MODES",
    "attach_quant_scorecard",
    "build_quant_scorecard",
    "compute_r_ratchet_stop",
    "evaluate_analysis_scorecard",
    "extract_confluence_factors",
    "extract_quant_scorecard",
    "is_ai_discretionary_source",
    "is_concordant_source",
    "is_quantitative_source",
    "parse_trailing_override",
    "resolve_effective_strategy_slot",
    "validate_quant_scorecard",
]
