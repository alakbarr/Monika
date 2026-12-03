# HITL Approval Lifecycle, Read-Only MT5 Observability & Trade PnL Integrity

> **Date**: 2026-12-03 | **Status**: `Approved`
> **Subsystems**: `core/config`, `core/streaming`, `domain/ports`, `application/agent`, `application/analysis/tools`, `application/execution`, `application/scheduler`, `infrastructure/brokers/mt5`, `infrastructure/database`, `interfaces/{telegram,dashboard,gateway}`, `scripts`

---

## 1. Root Cause Analysis

Forensic investigation of the `2026-12-03 08:08–08:25 WIB` Telegram transcript revealed three interacting production defect clusters:

1. **Trade Closure & Reconciliation PnL Blindspots (`scripts/heal_kill_switch_state.py`, `mt5/execution.py`, `_order_reconciler_helpers.py`, `emergency_manager.py`, `performance.py`)**:
   - `scripts/heal_kill_switch_state.py` closes open `Position` and `PaperTradeRecord` rows (`exit_reason="data_healing"`) without querying MT5 deals or OHLCV closing bars, leaving `pnl`, `exit_price`, `pnl_pct`, and `holding_hours` as `None`.
   - `MT5ExecutionComponent.sync_positions_from_mt5` skips deal reconciliation on `mt5_vol == 0` and closes missing tickets even when `_get_deal_history(ticket)` returns `[]`, while `_order_reconciler_helpers.py` converts missing deals (`deals == []`) into fake `exit_price = entry_price` and `pnl_usd = 0.0` inside `TradeOutcome`.
   - `_close_paper_position` (`emergency_manager.py`), `_trigger_actions.py`, `trailing_stop_manager.py`, and `close_open_positions_batch` close paper `Position` records without setting `Position.pnl`.
   - `Position` lacks mapped DB columns for `exit_price`, `exit_reason`, and `accounting_status`; `PaperTradeRecord.pnl_usd` always returns `None`; `handle_get_trade_history` hides Live `Position` rows under default `mode=""` whenever paper trades exist; and `handle_get_pnl_summary` reports unverified null-PnL closures inside verified totals.

2. **Missing/Broken Read-Only MT5 Inspection (`mt5/execution.py`, `performance.py`, `execution_handlers.py`, `code_execution_rpc.py`)**:
   - `_get_deal_history` / `_get_order_history` (`mt5/order_ops.py`) are internal-only and not exposed as read-only chat tools, while `MT5ExecutionComponent.get_deal_history` & `get_order_history` silently drop `symbol`, `date_from`, and `date_to` (breaking startup recovery in `infrastructure/storage/pending_action.py:433` when `broker_ticket` is `None`).
   - `handle_get_broker_expenses_summary` calls nonexistent `getattr(mt5_client, "mt5", None)` -> always returns `0` deals.
   - `handle_get_mt5_broker_logs` ignores `MQL5/Logs/`, ignores `term_info.data_path` (`/portable`), forces UTF-16LE decoding with `errors="replace"` (corrupting UTF-8 logs), uses UTC-only date, and lacks filtering/spilling.
   - `DEFAULT_SANDBOX_TOOLS` omits broker/trade history read tools, forcing the agent into `terminal` (rightly gated behind HITL to protect `.env` and workspace writes).

3. **Creation-Time HITL Clock, 9-Minute Post-Proposal Spin & Stream Lease Expiry (`pending_actions.py`, `action_state.py`, `action_execution.py`, `turn_runner.py`, `streaming_lease.py`)**:
   - `PendingAction.__init__` sets `expires_at = created_at + 90s` mid-turn rather than on UI presentation (`media.py`, `ws/agent_chat_turn.py`, `voice_handler.py`), causing immediate `"Action expired"` errors when the turn exceeds 90s; end-of-turn persistence uses unawaited `create_task`.
   - `ToolDispatchCoordinator` / `TurnRunner` continue running `max_turns >= 20` after `pending_operator_approval`, wasting ~9 min / 262k tokens and overwriting single-slot `_last_intercepted_pending`.
   - Extending HITL TTL on `place_order` requires strict fail-closed confirmation-time validation (`entry_price` snapshot at proposal time for `0.5 ATR` market slippage protection and fresh `account_equity=None` lookup at click time).
   - Static stream leases (`60s` WS, `120s` Telegram, `180s` Gateway) expire during long tool/thinking phases without background keepalive.

---

## 2. Target Architecture & Invariants

- **Pillar 1 (Accounting Truth & Alembic Migration)**:
  - Add nullable mapped columns `exit_price` (`Float`), `exit_reason` (`String(50)`), and `accounting_status` (`String(30)`) on `Position` via idempotent Alembic `0003_position_exit_columns.py`, maintaining full backward compatibility with transient `_mt5_exit_price`/`_mt5_close_reason` properties.
  - Persist `accounting_status="unreconciled_missing_deal"` (and `TradeOutcome.exit_reason="ext_close_unreconciled"`, <=30 chars) rather than fabricating `$0.00` breakeven on missing broker deals; backfill closed null-PnL positions idempotently on subsequent broker/OHLCV syncs and via `scripts/heal_kill_switch_state.py --backfill-unreconciled --confirm`.
- **Pillar 2 (Read-Only MT5 Broker & Log Tools)**:
  - Implement full `(ticket, symbol, date_from, date_to, broker_utc_offset_seconds, as_dicts)` support in `_get_deal_history` / `_get_order_history`, `MT5ExecutionComponent`, `BrokerGatewayPort`, and `BrokerPort` adapters.
  - Fix `handle_get_broker_expenses_summary`; expose `ToolCapability.READ`, `parallel_safe=True` tools `get_mt5_deal_history` and `get_mt5_order_history` across `registry.py`, `OPERATOR_INTERACTIVE_TOOLS`, `unified_registry.py`, `chat_tool_domain_router.py`, and `DEFAULT_SANDBOX_TOOLS`; upgrade `handle_get_mt5_broker_logs` for multi-root `Logs/` + `MQL5/Logs/`, byte-order UTF-16/UTF-8 detection, secret redaction, and `OutputSpiller`.
- **Pillar 3 (Presentation-Anchored HITL, Early Yield & Stream Lease Keepalive)**:
  - Separate unpresented transit ceiling (`max_unpresented_age_seconds=1800`) from operator decision TTL (`HitlConfig`: `pending_action_ttl_seconds=300` ops, `pending_trade_ttl_seconds=120` trade orders), stamped and persisted synchronously on delivery via `mark_pending_presented`.
  - Track ordered multi-proposal queues per turn (`_turn_pending_actions`), halt `UnifiedAgentLoop` immediately on interactive `pending_operator_approval` (with 1 fast tool-less synthesis turn via `try_interactive_final_synthesis`), and protect long turns with `keepalive_stream_lease` across Telegram, WebSocket, and Gateway.

---

## 3. Non-Negotiable Safety Boundaries Preserved
- Arbitary shell (`python`, `powershell`) and workspace mutations stay strictly gated behind HITL and `.env`/secret protections.
- `place_order` confirmation snapshots entry reference price at proposal time (enforcing `0.5 ATR` slippage bounds on market confirmation) and forces fresh equity lookup + `RiskGate` re-validation on click.
- Clean Architecture (`.importlinter`) strictly preserved (`domain` free of infra/app/interfaces).
