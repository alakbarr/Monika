# Decision Model v2 Fabric, Multimodal Cascade & Harness Optimization

> **Status:** `Implemented` | **Supersedes / Extends:** [decision_model_holistic_optimization.md](decision_model_holistic_optimization.md), [gemini_decision_and_cloud_antigravity.md](gemini_decision_and_cloud_antigravity.md)
> **Safety Anchor:** [PRD.md](../../PRD.md) (`FR-3.3`, `FR-3.6`, `FR-9.1`, `FR-9.4`, `FR-10.4`), `RiskGate` (`src/monika/domain/risk/risk_gate.py`)

---

## 1. Architecture Overview (Four Pillars)

| Pillar | Scope | Primary Modules | Key Guarantee |
|---|---|---|---|
| **Pilar 1: Core Decision Fabric v2** | `gemini-decision-2` primary, `google_native` Noul criteria wire serialization, Selective-Uncertainty Ensemble + Vision Guard, Closed-Loop Calibrator persistence | `_decision_parsing.py`, `decision_primitives.py`, `decision_ensemble.py`, `decision_calibrator.py`, `runtime_ports.py`, `gemini/provider.py` | 0 hardcoded provider names; monotonic `p_max` uncertainty gating; fail-closed NaN/None guards |
| **Pilar 2: Unified Batch & Ingress Defense** | SSOT `BatchedDecisionResult` chunk runner, RSS/OSINT/Twitter batch semantic injection scan, news/position/opportunity batching, `is_score_uncertain` score-spread routing | `_decision_batch.py`, `prompt_injection_scanner.py`, `decision_opportunity_triage.py`, `_news_responder.py`, `position_guardian.py` | Eliminates sequential QPS bursts while isolating adversarial payloads per item |
| **Pilar 3: Multimodal Visual, Macro & Trading Alpha** | DataFrame `multi_tf_chart_renderer`, ZOMA v2 6-question medium-res audit, Cognitive Strategy Dual-Process Cascade (`FAST_VETO`/`FAST_APPROVE`), Native PDF CB dot-plot scoring + footer injection guard, canonical calendar fallback, batched pattern context verifier, outcome-blind `TradeReflector` audit, `SpecialistPipeline` dead-chop pre-triage | `cognitive_strategy_auditor.py`, `chart_visual_auditor.py`, `multi_tf_chart_renderer.py`, `_cb_decision_scorer.py`, `_decision_calendar.py`, `reflector.py`, `specialist_pipeline.py` | `R:R >= 1.50` & `RiskGate` remain immutable; `shadow_telemetry` default prevents uncalibrated size inflation |
| **Pilar 4: Agentic Harness, Omnichannel & Evals** | Unified 1-pass EN+ID TurnStop (What-If strip + slang BUY/SELL + ledger verification), Archetype Mission Wave Auditor + conservative Evaluator Pre-Gate (`p_fail >= 0.80`), Stage-2 SQL suppression + Stage-1 fallback wiring, 64-option Single-Choice skill matcher, Hybrid `VoiceSafetyGate` (`CONTROL_BLOCKED` immutable, EN+ID negation), Inbound Photo/PDF Visual Injection Guard, MAST-14 & 10-Class `ToolErrorClass` Decision triage, 15 Decision benchmark specs & real Brier/ECE calibration | `_turn_stop_faithfulness.py`, `llm_wave_executor.py`, `mission_evaluator.py`, `decision_tool_router.py`, `unified_runtime.py`, `voice_safety_gate.py`, `media_vision.py`, `mast_telemetry.py`, `_remediation_playbook.py`, `decision_model_scorer.py`, `registry.py` | Zero bypass of HITL Approval Cards, RBAC/PermissionPolicy, or deterministic safety checks |

---

## 2. Invariants & Fail-Closed Boundaries

1. **Mechanical Fortress Supremacy:** Neither System-1 `FAST_APPROVE`, ZOMA `shadow_telemetry`, nor semantic `VoiceSafetyGate` may relax `RiskGate` (checks 1–37), override `R:R >= 1.50`, flip `paper_trading.enabled`, or skip MT5 lot step floor rounding.
2. **Vision & Multimodal Guard:** Text-only secondary models never receive raw image PNG bytes or PDF bytes; degraded visual states escalate fail-closed to System-2 or deterministic fallbacks.
3. **Immutable Control Commands:** Emergency voice transcripts matching `CONTROL_BLOCKED` return immediately before any Decision Model invocation; approved voice trades still require explicit Telegram Approval Card confirmation.
