# Decision Model Holistic Optimization (Phases 1–4)

> **Status:** `Implemented` | **Date:** `2026-12-08` | **Spec Scope:** Core Primitives, Ensemble/Calibration, Risk/Debate/ZOMA Guards, Macro/News/Memory/Portfolio Pipelines, Security/Harness/Compaction/Missions/Scorer

## 1. Architectural Invariants & Mechanical Fortress Contract
All Decision Model enhancements strictly obey Monika's core safety rules (`AGENTS.md` §1 & `PRD.md`):
- **Mechanical Fortress Immutable:** None of the 37 deterministic `RiskGate` checks, `POST /api/v1/kill`, `AIAgent_EA.mq5`, or deterministic `PositionGuardian` trailing stops are weakened, bypassed, or blocked by LLM/Decision Model latency.
- **Paper Trading Default Preserved:** `paper_trading.enabled: true` stays untouched across `config/settings.example.yaml` and schemas.
- **Layer Cleanliness:** Pure Decision helpers (`safe_finite_float`, `extract_binary_prob`) reside in `src/monika/core/primitives/decision_primitives.py`, native Decision client resolution (`resolve_native_decision_client`) resides in `src/monika/domain/ports/runtime_ports.py`, and zero-suppression type/lint compliance holds across all 20 `.importlinter` contracts.

## 2. Phase Breakdown
### Phase 1: Core Decision Hardening, Bugfixes, Calibration & Ensemble v2
- Fixed NaN/Inf/string `"NO"` boolean parsing, Score minimum offsets, bimodal uncertainty scoring, and `openrouter:typesafe/*` capability normalization.
- Implemented `DecisionCalibrator` model-specific CV Platt/Isotonic OOF calibration with temperature smoothing (`tau=0.03`).
- Implemented Asymmetric Brier-Weighted Ensemble v2 (`0.72 * gemini-decision-1 + 0.28 * opencode/jev-1.13-free`) with JS divergence reporting and fail-closed empty-key handling.

### Phase 2: Position Guard Math, Debate Evidence Audit & 4-Chart ZOMA
- Replaced hardcoded `0.33` position-exit defaults with continuous weighted probability + R-multiple (`pnl_r`) sizing in `PositionExitReviewer`.
- Added S2-Hard `evaluate_exit_hard_semantic` without deterministic bailouts, bounded strictly by deterministic `PositionGuardian` trailing floors.
- Added pure-semantic + deterministic Debate Evidence Auditor cascade (`verify_claims -> judge`) and 4-Chart Full-Bleed Packed TradingView R/R Box ZOMA visual invariance checks (`ZomaVisualAuditor`) gated by `debate_evidence_auditor` and `zoma_visual_auditor` configs.

### Phase 3: Macro CB Scorer, News Chunk=12 Urgent-Tail, Memory & Portfolio Triage
- Tightened deterministic `CentralBankDocScraper` negation windows (`32` chars + clause conjunction splits) and wired 60K Gemini D1 / Jev policy scorer (`scraping.cb_decision_scorer_enabled`).
- Configured news batch chunking (`decision_multi_item_chunk_size=12` on Gemini D1, auto-capped `<= 3` on Jev/OpenCode) and asymmetric urgent-tail veto (`urgent_tail_threshold=0.20`), plus gated `news_digest_verifier` fast-path (`news_classification.digest_decision_gate_enabled`).
- Added 14-class semantic failure taxonomy (`analysis.decision_failure_taxonomy_enabled`), 1-pass cross-encoder playbook/precedent reranker (`memory_supervisor.decision_reranker_enabled`), `ChronicleCurator` semantic pre-triage (`memory_supervisor.chronicle_decision_pretriage_enabled`), and portfolio crowding scale-capping (`analysis.portfolio_crowding_pretriage_enabled`, scaling `size_adjustments` strictly downward `<= 1.0`).

### Phase 4: Security Tier-2, Multilingual TurnStop, Compaction Salience, Mission Auditor & Scorer Metrics
- Added EN+ID semantic Tier-2 injection scanning (`PromptInjectionScanner.ascan_semantic`, `security.semantic_injection_tier2_enabled`), wired into async `WebReader` and `RssBaseScraper`.
- Added EN+ID TurnStop faithfulness verifier (`TurnStopAuditor._evaluate_multilingual_faithfulness_async`, `harness.turnstop_faithfulness_enabled`) checking draft claims against verified tool evidence.
- Added 1-pass Context Compaction salience scorer (`score_turns_salience_with_decision_model`, `context_compaction.salience_scorer_enabled`) preserving active operator risk rules and SL/TP levels inside `<pinned-constraints>`.
- Added Mission Wave Stall/Overfit/2x-Friction/Leakage Auditor (`audit_mission_wave_with_decision_model`, `harness.mission_wave_auditor_enabled`) inside `LlmMissionWaveExecutor`.
- Fixed BUG-6 (`_confidences[base_key]` lookup in `decision_model_scorer.py`) and added `mean_brier`, `ece`, `brier_skill_score`, `mean_entropy`, and `abstention_rate`.

## 3. Verification Strategy
Verified via all applicable repository gates (`ruff`, `lint-imports`, `pyright`, 100% statement+branch coverage across every modified `src/monika/` file, full pytest matrix, `generate_ast_docs.py --check`, `doctor --offline`, E2E suite, and full-pipeline production-parity simulation).
