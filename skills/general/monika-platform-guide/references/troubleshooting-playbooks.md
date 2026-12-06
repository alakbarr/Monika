# Closed-Loop Self-Diagnosis & Troubleshooting Playbooks

When any tool fails at runtime, `tool_outcome_processor` + `_remediation_playbook` classifies the error into 1 of **10 deterministic `ToolErrorClass` buckets** and attaches actionable remediation guidance:

| Class | Root Cause | Immediate Recovery Action |
| :--- | :--- | :--- |
| `UNKNOWN_OR_UNMOUNTED_TOOL` | Hallucinated/deferred tool name | Stop retrying verbatim. Run `tool_search` / `describe_tool` or `monika_api(action="discover")`. |
| `INVALID_CONFIG_KEY_OR_PROTECTED_FILE` | Bad config key or blocked direct edit on `settings.yaml` | Inspect canonical schema via `inspect_monika_runtime(section="config")` or `monika_api(GET /api/v1/config/schema)`. |
| `SCHEMA_OR_PARAMETER_ERROR` | Missing/malformed JSON arguments or type mismatch | Inspect exact schema via `describe_tool` and supply valid types (e.g., finite float, UTC ISO timestamp). |
| `RBAC_SAFEMODE_OR_ADMIN_ONLY` | Viewer role / Safe Mode / `HARD_DENIED` route | Never retry or obfuscate path/headers. Inform operator clearly which Admin/HITL privilege is needed. |
| `BROKER_MT5_EA_OR_DATA_STALE` | MT5 disconnected, `10030` fill mode rejection, ambiguous timeout, stale OHLCV | Inspect `ea_heartbeat.txt` (`magic=<int>` parity), verify `orders` snapshot diff reconciliation (`_order_reconciliation`), probe fill mode or fall back cleanly without blind order retries. |
| `SANDBOX_RPC_DENIED` | Python sandbox blocked IO/network/non-allowlisted RPC | Restrict code to `DEFAULT_SANDBOX_TOOLS` (`get_chart`, `get_market_quote`, `get_price_history`) or invoke domain tools directly. |
| `PROVIDER_QUOTA_OR_THINKING_TIMEOUT` | LLM 429 cooldown or reasoning stall | Trigger failover profile/slot cooldown handling; avoid tight immediate retries. |
| `WEB_SCRAPE_ANTIBOT_OR_PDF_LIMIT` | CAPTCHA / Cloudflare / truncated binary response | Do not attempt CAPTCHA bypass; escalate clean failure or switch to official macro feed sources. |
| `SKILL_LINTER_OR_VALIDATION` | Frontmatter / risk contract mismatch / Custom Indicator Fortress rejection | Fix lookahead, repainting, input mutation, or risk constant mismatch cited by validator. |
| `TRADING_DOMAIN_OR_RISKGATE_REJECTION` | Insufficient R:R, drawdown limit, spread budget, or invalid SL/TP bracket | Report exact `RiskGate` / `ev_rr_policy` rejection reason to operator; NEVER lower risk rails. |

## MT5 & Execution Diagnostic Checklists
- **Order Fill Mode `10030`**: Broker `type_filling` automatically probes symbol `filling_mode` bitmask (`FOK` / `IOC` / `RETURN`) sequentially without bypassing ticket validation.
- **Ambiguous Order Timeout**: Order submission NEVER auto-retries blindly; reconciles ticket/position snapshot diffs first to prevent duplicate exposure.
- **Trigger Evaluation Not Firing Custom Indicator**: Confirm indicator is `is_active=True`, `validation_status != "rejected"`, sufficient historical OHLCV bars exist before `now_utc`, and `ServiceMarketStorePort.list_ohlcv_bars` receives an active `tx`.
