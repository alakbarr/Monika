# Gemini Decision 1 QPS Burst Elimination & Failover Hardening

> **Status:** `Implemented` | **Date:** 2026-12-02 | **Reviewers:** Goldfish (`egm-design`) + Owner Sign-Off

## 1. Incident & Root Cause

On `2026-12-02 02:48:12–02:48:56`, `news_classification` (`primary: gemini-decision-1`) suffered 24× `HTTP 429: The query-per-second (QPS) limit for identical or near-identical request payloads has been exceeded` (`retry_delay=30.0s`) followed by a `45.0s` batch timeout, despite `gemini-decision-1` having 24 keys with `200 RPM / 50,000 TPM / 10,000 RPD` per key (~4–6 requests used/key/day).

Google's cross-key anti-spam QPS guard triggered because:
1. `_decision_batch.py` fired 1 HTTP POST per news item at 4 QPS with 96.07% identical JSON payloads (3,389 B static questions + 733 B static wrapper vs ~175 B unique article text).
2. `GeminiRateLimiter.acquire_lease()` never read `_model_qps_until` (written in `release_on_error()`), had no cross-role `min_dispatch_interval_seconds` pacing, and sorted by exact `rpd_ratio` before round-robin cursor (pinning low-count keys like `...6qpg`).
3. `auth_cooldown.py` slept 1.5s and retried into Google's 30s block; `slot_runner.py` classified raw `RateLimitError` as `TRANSIENT_RATE_LIMIT`, refused failover, and retried at `15.0s` / `22.5s` without jitter until `batch_timeout_seconds: 45.0` fired.

## 2. Implemented Architecture & Invariants

- **Native Multi-Item Decision Batching (`core/primitives/_decision_batch.py` + `core/config/_schemas_platform.py` + `application/analysis/prefetch/news_digest/classification.py`):**
  - Groups up to `decision_multi_item_chunk_size: 5` items into a single `/v1beta/decisions` call with shared `state["rubric"]` and item-anchored prefixed questions (`i1_impact`..`i5_impact`), preserving 100% of `_evaluate_impact_confidence()`, urgent-tail veto (`>= 0.25`), `>90m` stale `BREAKING` downgrade, and calendar prior overrides via shared `_score_item_answers()`.
  - Keeps `multi_item_batch: bool = False` default on `classify_news_batch_with_decision_model()` for caller backward compatibility; `decision_multi_item_batch: false` acts as an instant config kill-switch.
- **Active Cross-Role QPS Gate & Fair Key Rotation (`infrastructure/llm/rate_limiting/gemini_{quota_catalog,rate_limiter}.py`):**
  - Actively enforces `_model_qps_until[canon]` in `acquire_lease()`: waits atomically once when remaining `<= 5.0s` within budget, and fails fast with `GeminiQuotaExhaustedError(reason="qps_burst", all_keys_exhausted=True, earliest_ready_in=qps_wait)` when longer.
  - Enforces optional `min_dispatch_interval_seconds` (configured `0.5s` on `gemini-decision-1`) across all 12 roles with key-set & TPM-fit aware P0 preemption and 1% RPD bucketing (`int(rpd_ratio * 100)`).
- **Clean Failover & Anti-Thundering-Herd Jitter (`infrastructure/providers/{base/call_prep,gemini/rpc_error_classifier,gemini/auth_cooldown,provider_failover_classifier,failover/slot_runner}.py`):**
  - Preserves Google's `retryDelay` up to `60.0s` for `QPS_BURST`, extracts `.retry_after` and JSON `"retryDelay"` in `extract_retry_after()`, delegates short `<= 5.0s` QPS retries to `acquire_lease()` (zero double-sleep), fails fast on `> 5.0s` `QPS_BURST` for immediate `opencode/jev-1.13-free` failover (zero key/circuit poisoning), and adds positive jitter + `>25s` immediate failover on generic `TRANSIENT_RATE_LIMIT`.
