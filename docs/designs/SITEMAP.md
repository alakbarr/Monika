# Monika — EGM Design Specifications Sitemap

> **Elephant-Goldfish Model (EGM)** Index for Monika Algorithmic Trading Platform.
> Authoritative Specifications and Architectural Designs.

---

## 1. Overview & Architectural Grounding

This directory hosts the technical specifications drafted using the **Elephant-Goldfish Model (EGM)**. Every feature or architectural change within Monika that requires non-trivial design decisions must be specified and reviewed here before implementation.

All designs in this directory **must strictly adhere to**:
1. **The Mechanical Fortress** ([PRD.md](../../PRD.md)): AI proposes trade hypotheses; the deterministic `RiskGate` (`src/monika/domain/risk/risk_gate.py`) disposes. No LLM may execute orders directly.
2. **Fail-Closed Invariants** ([AGENTS.md](../../AGENTS.md)): Missing, stale, NaN, or unparseable market/equity data must reject or hold trades—never default open.
3. **Financial Precision**: All monetary and risk calculations must use `Decimal`. Order volume must be rounded **down** to the symbol's step constraint.
4. **Clean Architecture Boundary**: Domain layers never import Application, Infrastructure, or Interfaces.

---

## 2. EGM Lifecycle in Monika

```mermaid
flowchart TD
    A["1. /egm-brainstorm<br>(Concept Brief)"] --> B["2. /egm-draft<br>(Design Document)"]
    B --> C["3. /egm-review<br>(Goldfish 5-Stage Audit)"]
    C --> D{"Flaws Found?"}
    D -- Yes --> E["4. /egm-resolve<br>(Address Feedback)"]
    E --> C
    D -- No / Minor --> F["5. Human PR Approval<br>(Sign-off)"]
    F --> G["6. Implementation<br>(Code to Spec)"]
    G --> H["7. /egm-drift-report<br>(Periodic Drift Audit)"]
```

### Workflow Reference:
1. **Brainstorming**: Run `/egm-brainstorm <feature concept>` to explore constraints and generate `concepts_brief.md`.
2. **Drafting**: Run `/egm-draft` to iteratively compile the specification into `docs/designs/<feature-name>.md`.
3. **Adversarial Audit**: Run `/egm-review docs/designs/<feature-name>.md` to dispatch zero-context Goldfish subagents (`egm-zoom-out`, `egm-comprehension`, `egm-design`, `egm-implementation-readiness`).
4. **Resolution**: Run `/egm-resolve` to update the document based on Goldfish findings.
5. **Approval & Coding**: Once approved by the repository owner, write tests and code strictly matching the spec.
6. **Drift Detection**: Run `/egm-drift-report docs/designs/` periodically to ensure code and documents remain synchronized.

---

## 3. Specifications Index

| Specification | Author / Date | Status | Primary Subsystem | Target Files / Contracts |
| :------------ | :------------ | :----- | :---------------- | :----------------------- |
| [Database Architecture Modernization](database_architecture_modernization.md) | Antigravity Core / 2026-11-03 | `Implemented` | `infrastructure/database` | `src/monika/infrastructure/database/` |
| [Runtime Storage Separation & Layered Overlay](runtime_storage_separation.md) | Antigravity Core / 2026-11-03 | `Implemented` | `core/paths`, `application/skills`, `application/strategies` | `src/monika/core/paths.py`, `src/monika/application/skills/loader.py`, `src/monika/application/analysis/strategies/registry.py` |
| [Runtime Performance & 24/7 Stability Architecture](runtime_performance_and_stability_architecture.md) | Antigravity Core / 2026-11-03 | `Implemented` | `core/native`, `domain/indicators`, `application/services`, `orchestrator` | `src/monika/core/native/`, `src/monika/domain/indicators/`, `src/monika/application/` |
| [Modular Refactoring of God Modules](modular_refactor_of_god_modules.md) | Antigravity Core / 2026-11-04 | `Implemented` | `domain`, `application`, `infrastructure`, `core`, `frontend` | 14 files >1500 lines across `src/` and `frontend/` |
| [Polars Adoption & High-Throughput Quantitative Pipeline](polars_adoption_architecture.md) | Antigravity Core / 2026-11-04 | `Implemented` | `core/dataframe`, `domain/indicators`, `application/backtest` | `src/monika/core/dataframe/`, `src/monika/domain/indicators/`, `src/monika/application/backtest/` |
| [Ultra-Lightweight 24/7 Stability & High-Throughput](monika_ultra_lightweight_stability_spec.md) | Antigravity Core / 2026-11-04 | `Implemented` | `data_ingestion`, `indicators`, `network`, `database` | `src/monika/infrastructure/`, `src/monika/domain/indicators/`, `src/monika/application/services/` |
| [UI/UX Overhaul v6.0 — Institutional Swiss Precision](ui_ux_overhaul_v6.md) | Antigravity Design / 2026-11-11 | `Implemented` | `frontend`, `interfaces/cli`, `interfaces/cli/tui_app`, `interfaces/dashboard` | `frontend/src/`, `src/monika/interfaces/cli/`, `design/tokens/monika-tokens.json` |
| [Mechanical Fortress & Execution Hardening](risk_gate_and_execution_fortress_hardening.md) | Antigravity AI Engine / 2026-11-11 | `Implemented` | `domain/risk`, `application/execution`, `application/graph/nodes` | `src/monika/domain/risk/`, `src/monika/application/execution/`, `src/monika/application/graph/nodes/` |
| [Market Intelligence & Cognitive Graph Hardening](intelligence_and_cognitive_graph_hardening.md) | Antigravity AI Engine / 2026-11-11 | `In Review` | `application/graph`, `infrastructure/ml`, `domain/indicators`, `domain/macro` | `src/monika/application/graph/nodes/`, `src/monika/infrastructure/ml/`, `src/monika/domain/macro/` |
| [24/7 Runtime Hardening & Performance](monika_performance_and_architecture_hardening.md) | Antigravity Core / 2026-11-11 | `Implemented` | `database`, `ml`, `indicators`, `orchestrator`, `core/native` | `src/monika/infrastructure/database/`, `src/monika/infrastructure/ml/`, `src/monika/core/native/` |
| [Autonomous Runtime & Orchestrator Hardening](autonomous_runtime_and_orchestrator_hardening.md) | Antigravity AI Engine / 2026-11-12 | `Draft` | `application/scheduler`, `application/orchestrator`, `infrastructure/database`, `application/analysis/tools` | `src/monika/application/scheduler/`, `src/monika/infrastructure/database/`, `src/monika/application/analysis/tools/` |
| [Autonomous Agent Harness Evolution — Dual-Purpose Institutional Agent Harness](monika_autonomous_agent_harness_evolution.md) | Antigravity AI Engine / 2026-11-12 | `Deprecated` | `application/agent/harness`, `application/analysis/tools` | `src/monika/application/agent/harness/`, `src/monika/application/analysis/tools/` |
| [Comprehensive Agent Harness Architecture Modernization](comprehensive_harness_enhancement_spec.md) | Antigravity AI Engine / 2026-11-13 | `Deprecated` | `application/agent`, `application/tools`, `infrastructure/sandboxes` | `src/monika/application/agent/`, `src/monika/application/analysis/tools/`, `src/monika/infrastructure/sandboxes/` |
| [Next-Generation Autonomous Agent Harness Architecture](nextgen_agent_harness_architecture.md) | Antigravity Core / 2026-11-13 | `Deprecated` | `application/agent/harness`, `application/analysis/tools`, `domain/risk` | `src/monika/application/agent/harness/`, `src/monika/application/analysis/tools/`, `src/monika/domain/risk/` |
| [Unified General-Purpose & Institutional Trading Agent Harness](monika_unified_general_and_trading_harness.md) | Antigravity AI Engine / 2026-11-13 | `Approved` | `application/agent`, `analysis/tools`, `domain/risk`, `infrastructure`, `interfaces` | `src/monika/application/agent/`, `src/monika/application/analysis/`, `src/monika/infrastructure/`, `src/monika/interfaces/` |
| [SOTA Unified Harness Architecture & Hardening Delta (Post-v5.1.0)](monika_sota_unified_harness_architecture.md) | Antigravity AI Engine / 2026-11-13 | `Implemented` | `core`, `domain`, `application`, `infrastructure`, `interfaces`, `frontend` | `src/monika/core/`, `src/monika/domain/`, `src/monika/application/`, `src/monika/infrastructure/`, `src/monika/interfaces/`, `frontend/` |
| [Subscription LLM Providers Overhaul](subscription_providers_overhaul.md) | Antigravity AI Engine / 2026-11-13 | `Approved` | `infrastructure/providers`, `infrastructure/credentials`, `core/security`, `core/analytics`, `interfaces/cli` | `src/monika/infrastructure/providers/`, `src/monika/infrastructure/credentials/`, `src/monika/core/security/`, `src/monika/core/analytics/`, `src/monika/interfaces/cli/` |
| [End-to-End AI Analysis Accuracy & Harness Hardening](ai_analysis_accuracy_pipeline.md) | Antigravity AI Engine / 2026-11-16 | `Approved` | `core`, `domain/risk`, `infrastructure`, `application` | `src/monika/infrastructure/providers/`, `src/monika/application/agent/harness/`, `src/monika/application/analysis/`, `src/monika/application/scheduler/`, `src/monika/application/backtest/` |
| [Multi-Asset Quantitative Strategy Profiles & Fortress Calibration](multi_asset_quant_profiles.md) | Antigravity Core / 2026-11-16 | `Implemented` | `core/config`, `domain`, `application`, `interfaces`, `frontend` | `src/monika/core/config/strategy_profiles.py`, `src/monika/application/analysis/strategies/`, `src/monika/application/backtest/`, `src/monika/interfaces/` |
| [Antigravity Bridge ACP Hardening & OAuth Ban-Risk Elimination](antigravity_bridge_acp_hardening.md) | Antigravity Core / 2026-11-17 | `Implemented` | `scripts`, `infrastructure/auth`, `infrastructure/providers`, `interfaces/cli`, `config` | `scripts/antigravity_bridge_server.py`, `src/monika/infrastructure/auth/antigravity_bridge.py`, `src/monika/infrastructure/providers/{antigravity_provider,provider_registry,gemini_provider,openai_provider}.py` |
| [Hybrid 8-Asset Profile-B Safety Calibration & Parallel Antigravity ACP (Option 3)](hybrid_8asset_profile_b_and_parallel_acp.md) | Antigravity Core / 2026-11-17 | `Implemented` | `scripts`, `domain/risk`, `application/execution`, `infrastructure/ml`, `config` | `scripts/antigravity_bridge_server.py`, `src/monika/domain/risk/{position_sizing,portfolio_correlation_gate,evaluators/portfolio_checks}.py`, `src/monika/application/execution/service/executors/analysis_preflight.py`, `config/settings.yaml` |
| [Hybrid (`AI + Quant`) High-Profitability & Execution Parity Architecture](hybrid_profitability_architecture.md) | Antigravity Core / 2026-11-18 | `Implemented` | `core`, `domain`, `application`, `interfaces`, `frontend` | `src/monika/core/{config/strategy_profiles,risk/trailing_math,analytics/paper_tracker}.py`, `src/monika/domain/risk/`, `src/monika/application/{analysis,backtest,execution,graph,scheduler}/`, `frontend/` |
| [Phase 1 Forensic Remediation & Core Architecture Hardening](phase1_core_architecture_hardening.md) | Antigravity Core / 2026-11-18 | `Implemented` | `core`, `domain/indicators`, `application`, `infrastructure`, `interfaces` | `src/monika/core/`, `src/monika/core/native/monika_core_rs/`, `.importlinter`, `config/settings.example.yaml`, `pyproject.toml`, `Dockerfile` |
| [Gemini Decision 1 & Cloud Antigravity Managed Agent Integration](gemini_decision_and_cloud_antigravity.md) | Antigravity Core / 2026-11-25 | `Implemented` | `core/analytics`, `core/primitives`, `infrastructure/providers/gemini`, `infrastructure/providers/failover`, `application/benchmark` | `src/monika/core/analytics/gemini_model_families.py`, `src/monika/infrastructure/providers/gemini/{decision_provider,interactions_provider}.py`, `config/settings.example.yaml` |
| [Phase 2 Forensic Remediation & Mechanical Fortress Hardening](phase2_domain_fortress_remediation.md) | Antigravity Core / 2026-11-19 | `Implemented` | `domain`, `application`, `infrastructure`, `interfaces`, `config` | `src/monika/domain/`, `src/monika/infrastructure/database/repositories/risk_repository.py`, `src/monika/application/bootstrap.py`, `tests/architecture/test_layer_contracts.py` |
| [Multi-Asset Edge Optimization & Mechanical Fortress Parity](edge_optimization_and_fortress_parity.md) | Antigravity Core / 2026-11-25 | `Approved` | `core/config`, `application/analysis`, `application/backtest`, `application/graph`, `application/scheduler`, `skills`, `config` | `src/monika/application/analysis/strategies/`, `src/monika/application/backtest/pit_quant_runner.py`, `src/monika/application/scheduler/edge_strategy_runner.py`, `src/monika/application/graph/nodes/`, `src/monika/core/config/strategy_profiles.py` |
| [AI/LLM Trading Edge, Intraday Intelligence & Pipeline Integrity](ai_llm_edge_and_intraday_intelligence.md) | Antigravity Core / 2026-11-25 | `In Review` | `core/risk`, `domain/risk`, `domain/execution`, `infrastructure/providers`, `application/analysis`, `application/graph`, `skills` | `src/monika/core/risk/{trailing_math,quant_scorecard}.py`, `src/monika/domain/{risk/evaluators/market_checks,execution/market_friction}.py`, `src/monika/infrastructure/providers/gemini/auth_cooldown.py`, `src/monika/application/{analysis,graph}/`, `skills/trading/` |
| [Antigravity ACP v3 — Mandatory Isolated Multi-Profile Bridge](antigravity_acp_multi_profile_architecture.md) | Antigravity Core / 2026-11-25 | `Implemented` | `core/config`, `infrastructure/auth`, `infrastructure/providers`, `interfaces/dashboard` | `src/monika/infrastructure/auth/antigravity_profiles.py`, `acp_pool.py`, `frontend/src/components/panels/SystemPanel.tsx` |
| [Main Analysis Pipeline Edge Audit & High-Precision Optimization (v2)](main_pipeline_edge_optimization_v2.md) | Antigravity Core / 2026-11-26 | `Approved` | `core/config`, `domain/risk`, `infrastructure`, `application/analysis`, `application/graph`, `application/scheduler`, `application/backtest`, `skills`, `config` | `src/monika/infrastructure/data_ingestion/sources/`, `src/monika/application/analysis/{calculators,strategies,debate,stages,arbitration,prefetch}/`, `src/monika/core/config/strategy_profiles.py`, `config/settings.yaml` |
| [EGM-Audited Rust Acceleration & Runtime Optimization Roadmap (v2)](rust_acceleration_roadmap_v2.md) | Antigravity Core / 2026-11-27 | `Approved` | `core/native`, `domain/indicators`, `domain/market`, `domain/risk`, `application/backtest`, `infrastructure/database` | `src/monika/core/native/`, `src/monika/domain/{indicators,market,risk}/`, `src/monika/application/{backtest,analysis,scheduler,services}/`, `src/monika/infrastructure/database/` |
| [Ultra-Lightweight, Zero-Contention Scraper Engine Architecture](scraper_engine_ultra_lightweight_architecture.md) | Antigravity Core / 2026-11-28 | `Approved` | `infrastructure/{data_ingestion,browser,network,database}`, `application/{scheduler,agent/monitors,orchestrator,analysis}`, `core/{security,native}` | `src/monika/infrastructure/data_ingestion/`, `src/monika/infrastructure/browser/`, `src/monika/infrastructure/network/`, `src/monika/application/scheduler/` |
| [OpenCode v2 Dual-Transport & Keyless Free-Tier Integration](opencode_v2_dual_transport_overhaul.md) | Antigravity Core / 2026-11-29 | `Implemented` | `infrastructure/providers/opencode`, `infrastructure/auth`, `core/analytics`, `application/diagnostics`, `interfaces/cli` | `src/monika/infrastructure/providers/opencode/`, `src/monika/infrastructure/providers/{factory,provider_registry,provider_failover_classifier}.py`, `src/monika/core/analytics/pricing.py` |
| [Macro-Regime Archetype Council (`hybrid_macro_council`)](macro_regime_archetype_council.md) | Antigravity Core / 2026-11-30 | `Approved` | `core/risk`, `core/config`, `domain/risk`, `infrastructure/data_ingestion`, `application/analysis/council`, `application/scheduler`, `interfaces`, `frontend` | `src/monika/core/risk/ev_rr_policy.py`, `src/monika/core/config/strategy_profiles.py`, `src/monika/domain/risk/`, `src/monika/application/analysis/council/`, `src/monika/application/scheduler/` |
| [Unified Cognitive Chat & Full-Ecosystem Intelligence Architecture](cognitive_chat_unified_architecture.md) | Antigravity Core / 2026-12-01 | `Implemented` | `core`, `application/agent`, `application/analysis`, `application/scheduler`, `infrastructure`, `interfaces`, `skills` | `src/monika/application/agent/`, `src/monika/application/analysis/tools/`, `src/monika/core/config/role_profiles.py`, `src/monika/interfaces/`, `skills/general/monika-platform-guide/` |
| [LLM Reliability, Monotonic Timeout & Concurrency Hardening](llm_reliability_and_timeout_hardening.md) | Antigravity Core / 2026-12-01 | `Approved` | `core/config`, `core/primitives`, `application/agent/harness`, `application/analysis`, `application/graph/nodes/debate`, `application/scheduler`, `infrastructure/auth`, `infrastructure/providers` | `src/monika/core/config/role_wall_clock.py`, `src/monika/application/agent/harness/turn_runner.py`, `src/monika/infrastructure/auth/acp_protocol.py`, `src/monika/infrastructure/providers/{antigravity_provider,failover/slot_runner,gemini/auth_cooldown}.py`, `config/settings.yaml` |
| *(Example / Template)* | Monika Team | Template | `domain/risk` | `src/monika/domain/risk/` |

> *Status values: `Draft` | `In Review` | `Approved` | `Implemented` | `Deprecated`*
