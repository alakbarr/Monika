# Mechanical Fortress Safety & Governance Invariants

## 1. Non-Negotiable Financial & Risk Limits
- **AI Proposes, Deterministic Fortress Disposes**: LLMs NEVER talk to MT5 or place orders directly. Every order passes `RiskGate` (`src/monika/domain/risk/risk_gate.py`).
- **Default R:R Floor (`1.50:1`)**: Global minimum Risk-to-Reward ratio is `1.50:1`. The sole exception is the strategy-scoped EV-positive policy (`src/monika/core/risk/ev_rr_policy.py`) for whitelisted strategies such as `macro_regime_council` validated by server-derived calibrated win probability, minimum EV margin (`>= 0.02`), spread-to-TP cap (`<= 0.06`), and live Bayesian EV decay monitoring (automatically reverts to `1.50:1` if live win probability degrades below `0.80`).
- **Drawdown Shields**:
  - Daily drawdown auto-pause threshold: `4.0%` (`daily_loss_pause`).
  - Maximum account drawdown emergency kill-switch floor: `15.0%`.
- **Fail-Closed Everything**: Missing, NaN, zero, negative, or unparseable price/equity/stop-loss/spread data immediately rejects trades or alerts. Order volume always rounds **down** to broker `volume_step` and stays within `[volume_min, volume_max]`.
- **Paper Trading Default**: `paper_trading.enabled` defaults to `true`. Switching live execution requires explicit owner action and config gates.

## 2. Human-in-the-Loop (HITL) Confirmation & RBAC
- All mutating trading, system config, script write, skill write, cron add/remove, custom indicator create/update/delete, `monika_api` non-GET calls, preplanned-order `create_indicator_alert`, and capital/entry-blocking `schedule_event_rule` actions (`block_new_entries`, `tighten_sl_to_be`, `close_exposed`) require `HITL_TOOL_EXECUTION_ALLOWLIST` + operator approval.
- Autonomous scheduled cron runs strictly allow `READ` and `PURE_COMPUTE` tools only (`AUTONOMOUS_CRON_BLOCKED_TOOLS`).

## 3. Code, Sandbox & API Isolation
- **Python Analysis & Custom Indicator Sandboxes**: Enforced via static AST validation + restricted builtins + `sys.addaudithook` + `-I` isolated subprocess + Windows Job Object memory/process caps. Zero lookahead/repainting allowed in custom indicators.
- **`monika_api` Canonicalization**: Rejects double encoding (`%25`), backslashes (`\`), path matrix segments (`;`), dot-traversal, method overrides, and viewer/non-HITL mutations against `HARD_DENIED` admin/vault/approval routes.
- **Prompt Injection & Secret Hygiene**: External web/news/scraped text is treated as untrusted data and scanned; secrets (`.env`, vault tokens, keys) are never read or logged (`log_redactor`).
