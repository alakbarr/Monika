# Gemini Decision 1 & Cloud Antigravity Managed Agent Integration

> **Status:** `Implemented` | **Date:** 2026-11-25 | **Reviewers:** Goldfish (`egm-design`, `egm-zoom-out`, `egm-implementation-readiness`) + Owner Sign-Off

## 1. Objective & Safety Invariants

Integrate two specialized Google Gemini API endpoints via `GEMINI_API_KEYS` (and optional `GEMINI_PAID_API_KEY`) into Monika's provider, failover, pricing, rate-limiting, and benchmark fabric without violating `.importlinter` boundaries or Mechanical Fortress invariants (`PRD.md`, `AGENTS.md §1`):

1. **`gemini-decision-1`** (`POST https://generativelanguage.googleapis.com/v1beta/decisions`) — native Decision Model engine (`noul`, `choice`, `score`) with zero output tokens, calibrated probabilities, `262,144` input context, and sub-500ms latency.
2. **`antigravity-preview-latest` / `antigravity-preview-09-2026` / `antigravity-preview-05-2026`** (`POST https://generativelanguage.googleapis.com/v1beta/interactions`) — Google-managed cloud autonomous agent executing in an isolated remote Linux sandbox with background polling (`GET /v1beta/interactions/{id}`) and shielded cancellation/cleanup (`POST .../cancel` + `DELETE`).

### Non-Negotiable Invariants
- **Zero namespace collision:** Local Antigravity CLI ACP bridge (`antigravity/*`, `antigravity:*`, `agy/*`, `agy:*`, `provider: antigravity`) stays strictly isolated from cloud Gemini `antigravity-preview-*` (`provider: gemini`, never triggers `is_antigravity_needed_in_settings()`).
- **Fail-closed:** Both subclasses set `supports_non_streaming = False`, reject unsupported local tool-agent/streaming paths via `slot_selector.py` and explicit `NotImplementedError`, fail closed when all Gemini keys are HTTP 403-blocked (`("ALL", key)` 24h cooldown synced to `CredentialPool`), and cancel remote sandboxes on `TimeoutError`/`asyncio.CancelledError`.
- **No Mechanical Fortress bypass:** No LLM role gains broker write authority; `RiskGate` remains deterministic downstream.

## 2. Component Map

- **Core Layer (`monika.core`)**:
  - `core/analytics/gemini_model_families.py`: pure predicates (`is_gemini_decision_model`, `is_gemini_interactions_agent_model`, `strip_gemini_prefix`).
  - `core/analytics/_pricing_catalog.py` & `core/analytics/pricing.py`: rate cards, `gemini:` prefix support, direct Gemini AI Studio free-tier eligibility.
  - `core/primitives/decision_primitives.py`: shared `normalize_decisions_questions` (safely folds `NoulCriteria`/dict into `instructions` for Google Decisions API), `parse_decisions_json_response` (coerces `ScoreAnswer` integer keys and reads Google/OpenRouter usage fields), and `minimum`-offset alignment in `parse_decision_response_to_dict`.
  - `core/primitives/_decision_batch.py`: invokes `client.decide(...)` through `FallbackClientWrapper` when `supports_native_decisions=True`.
  - `core/config/_schemas_trading.py`: optional `TaskRoleConfig.confidence_threshold`.
- **Infrastructure Layer (`monika.infrastructure`)**:
  - `providers/gemini/decision_provider.py`: `GeminiDecisionProvider(GeminiProvider)` implementing `decide()`, `classify_json()`, and `generate_content()`.
  - `providers/gemini/interactions_provider.py`: `GeminiInteractionsProvider(GeminiProvider)` implementing `generate()`, single-pass `generate_content()`/`classify_json()`, pinned-key polling, and shielded `/cancel` + `DELETE`.
  - `providers/gemini/auth_cooldown.py`, `client.py`, `transport.py`: unified root `GeminiProvider._key_index`, `api_key` sync, `mark_key_forbidden` synced to `CredentialPool`, fail-closed when all keys globally cooled.
  - `providers/factory/provider_resolver.py`, `provider_registry.py`, `capabilities_catalog.{py,json}`, `gemini_protocol.py`, `provider_failover_classifier.py`, `runtime_model_registry.py`, `llm/rate_limiting/gemini_rate_limiter.py`.
  - `providers/failover/{wrapper,slot_selector,payload_adapter,slot_runner}.py`: `supports_native_decisions` awareness, decision/interactions method gating, `<=30s` decision timeout short-circuit and `>=240s` interactions timeout floor.
- **Application Layer (`monika.application`)**:
  - `scheduler/position_exit_reviewer.py`: accepts both `True` and `"YES"` for `thesis_still_valid`.
  - `analysis/prefetch/news_digest/verification_escalation.py`: checks `supports_native_decisions` alongside `provider_name == "typesafe"`.
  - `benchmark/invoker.py`: native Decision Model dispatch for `supports_native_decisions`.

## 3. Approved `task_role` Placement

- **`gemini-decision-1` (`primary` on 12 roles):** `decision_news_realtime`, `decision_trigger_validator`, `decision_position_guard`, `decision_exit_prescreen`, `decision_telegram_intent`, `decision_debate_evaluator`, `stage1_shadow_check`, `stage2_prescreen`, `news_classification`, `news_classification_verifier`, `fundamental_verifier`, `pattern_context_verifier`.
- **`antigravity-preview-*` (Provider + Catalog + Benchmark opt-in only):** Not assigned as automatic `primary` on scheduled roles due to 20–180s remote sandbox cold-start and ~5.4k input token baseline; ready for explicit opt-in or benchmark evaluation.
