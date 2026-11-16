# EGM-019: Multi-Asset Quantitative Strategy Profiles & Fortress Calibration

> **Status**: `Implemented`
> **Author**: Antigravity Core / 2026-11-16
> **Primary Subsystems**: `core/config`, `domain/market`, `domain/risk`, `application/analysis/strategies`, `application/execution`, `application/backtest`, `interfaces/{cli,dashboard,telegram}`, `frontend/`

---

## 1. Purpose & Targets

Provide user-selectable multi-asset quantitative strategy profiles (`profile_a_conservative`, `profile_b_optimal`, `profile_c_low_dd`, alongside clean-install default `ai_only`) built on three orthogonal, causal strategies:

1. **`connors_rsi2_equity`** (`D1` long mean-reversion across 303 US Equity CFDs): `US500 > SMA(50)` + `Stock Close > SMA(150)` + `Wilder RSI(2) <= threshold` at NYSE Cash Open (`09:30-09:40 ET`), `SL = 2.0 * ATR(14)`, `TP >= max(3.0 * ATR(14), 1.5R + 1 tick)`, exit on `D1 Close > SMA(5)` or `max_hold_trading_days`.
2. **`asia_brk_metals`** (`M15` Asian range breakout on `XAUUSD`, `XAGUSD`): Asian range (`01:00-05:59 UTC`) breakout during `06:00-11:59 UTC` aligned with `D1 EMA(20)/EMA(50)`, `H4 ATR SL = 1.5x`, `TP >= 1.5R + 1 tick`, `metals_m15_be65` breakeven lock (`+0.65R -> +0.15R`), `12h` / Friday `20:30 UTC` cutoff.
3. **`metals_donchian_trend`** (`H4` Donchian(20) breakout trend-following on `XAUUSD`, `XAGUSD`): Causal `Donchian(20) shift(1)` breakout aligned with `D1 Close > EMA(20)`, rollover & gap guards, `H4 ATR SL = 1.5x`, `TP = 5.0 * SL`, managed by `metals_h4_ema20_trail` (`+1.2R` trigger, `max_hold_hours = 192h`).

---

## 2. Mechanical Fortress & Safety Invariants

- **Clean-install defaults**: `config/settings.example.yaml` keeps `strategy_profile: "ai_only"`, `decision_mode: "ai_only"`, `paper_trading.enabled: true`.
- **Fail-closed risk controls**:
  - `RiskGate` enforces per-profile concurrent caps (`us_equity_max_concurrent`, `metals_max_concurrent`, `max_concurrent_positions`), `slot_decay_weights`, pure `%` compounding when `max_risk_amount_usd: null` paired with `>= 200%` free-margin headroom check (`PositionSizer`), and hedging vs netting account mode checks.
  - All broker symbols resolve via `canonical_tick_symbol` / `symbol_query_aliases` across MT5 `#`-prefixed & `.US` Equity CFDs, including swap financing mode 6 (`estimate_swap_cost`).
  - Strategy attribution (`source_strategy_id`, `decision_source`, `trailing_override_json`) and scoped uniqueness (`is_paper`, `source_strategy_id`) are persisted via Alembic `0022_add_strategy_attribution_and_slot_scope`.
- **Execution mode governance (`PRD.md FR-3.5`, `FR-5.3`)**:
  - `decision_mode` accepts `"ai_only"`, `"quant_profile"`, and `"hybrid"`.
  - Switching profiles or toggling strategies via CLI, Web API, or Telegram strictly preserves `paper_trading.enabled` unless explicitly graduated/changed via separate governance actions.

---

## 3. Selectable Profiles (SSOT: `src/monika/core/config/strategy_profiles.py`)

| Profile ID | Label | `decision_mode` | Base Risk | Equity RSI(2) Max | Equity/Metals Slots |
| :--- | :--- | :--- | :--- | :--- | :--- |
| `profile_a_conservative` | Profil A (Conservative) | `quant_profile` | `1.85%` | `20.0` | `12` / `2` (`14` total) |
| `profile_b_optimal` | Profil B (Optimal Recommended) | `quant_profile` | `2.00%` | `20.0` | `12` / `2` (`14` total) |
| `profile_c_low_dd` | Profil C (Low-DD) | `quant_profile` | `1.50%` | `15.0` | `10` / `2` (`12` total) |
| `ai_only` | AI-Only (Clean Default) | `ai_only` | `1.25%` | `N/A` | Default fortress |
