"""Benchmark configuration constants — single source of truth for magic numbers."""

# Score blending weights (Generation Model: LLM Judge + Deterministic)
SCORE_BLEND_JUDGE_WEIGHT = 0.6
SCORE_BLEND_DETERMINISTIC_WEIGHT = 0.4

# Decision Model scoring weights (Latency-Critical & Deterministic)
DECISION_WEIGHT_ACCURACY = 0.40
DECISION_WEIGHT_LATENCY = 0.35
DECISION_WEIGHT_CALIBRATION = 0.15
DECISION_WEIGHT_SCHEMA = 0.10
DECISION_LATENCY_TARGET_MS = 100.0
DECISION_LATENCY_CEILING_MS = 1000.0

# Truncation limits
MAX_RAW_OUTPUT_STORAGE = 8000
MAX_CONTEXT_CHARS_FOR_JUDGE = 32000
MAX_PROMPT_TRUNCATE = 6000

# Hallucination penalties
HALLUCINATION_PENALTIES = {"none": 0.0, "low": 0.5, "medium": 1.5, "high": 3.5}

# Execution Defaults
DEFAULT_TEMPERATURE = 0.0
DEFAULT_CONCURRENCY = 4
DEFAULT_SEED = 42
