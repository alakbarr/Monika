---
name: risk-management-principles
description: "Intraday range edge risk management, SL placement rules, and sizing gates."
category: TRADING
version: 1.0.0
platforms: [windows, linux, macos]
tags: [risk, lot, drawdown, sl, invalidation, margin, risk_management, position_sizing, stop_loss, adr, atr, operator]
---

# Risk Management Principles & Capital Preservation Fortress

## 1. Mathematical Position Sizing & Formulas
Position sizing is deterministically computed by `src/monika/domain/execution/sizing_calculator.py` and `src/monika/domain/risk/position_sizing.py` (`calculate_position_size` tool) using fixed fractional risk:

$$\text{Risk Amount (\$) } = \text{Account Equity} \times \text{Risk Percentage (e.g. 1.0\%)}$$
$$\text{Lot Size} = \frac{\text{Risk Amount (\$) }}{\text{SL Distance (Points)} \times \text{Tick Value per Point}}$$

### Concrete Sizing Formula Illustration [ILLUSTRATIVE MATH ONLY — NEVER QUOTE AS LIVE PRICE]:
- **Account Equity**: $\$10,000.00$
- **Risk Allocation**: $1.0\% = \$100.00$
- **FX Structural SL Distance**: $\Delta_{\text{SL}} = 25.0\text{ pips} = 250\text{ points}$ from live verified entry price $P_{\text{live}}$
- **Tick Value**: $\$1.00$ per point per standard lot ($100,000$ units)
- **Calculated Lot Size**: $\frac{\$100.00}{250 \times \$1.00} = \mathbf{0.40\text{ Lots}}$

## 2. Mandatory Stop Loss & Take Profit Invariants
- **Structural Placement**: SL MUST be placed strictly beyond a verified swing high/low, Order Block boundary, or FVG invalidation (with a 0.15–0.25x ATR buffer).
- **ATR Distance Floor**: SL distance MUST be $\ge 1.0\times\text{ ATR}(14, \text{H4})$ (or ADR-harmonized floor $\ge 0.95\times\text{ATR}$ / $\le 50\%$ ADR) to ensure the position is not stopped out by spread or micro-noise.
- **ADR Distance Ceiling**: Intraday SL distance MUST stay $\le 75\%$ of Daily ADR (or adaptive volatile ceiling $\le \max(75\%\text{ ADR}, 1.35\times\text{ATR}(14, \text{H4}))$).
- **Take Profit Target Band**: TP must land inside $40\%\text{--}90\%$ of Daily ADR at a verified structural level.
- **Reward-to-Risk (R:R)**: Minimum $1.50:1$ (hard floor for intraday execution); preferred target $1:2.00$ or higher.
- **SL Tampering Prohibition**: NEVER widen or remove a stop loss post-execution.

## 3. Portfolio & Drawdown Risk Gates (Binding)
1. **Daily Drawdown Limit**:
   - Standard Daily Drawdown Ceiling: $\mathbf{4.0\%}$ (triggers system-level pause on new entries).
   - Absolute Hard Emergency Kill-Switch: operator-triggered (manual kill switch) on top of the configured daily ceiling.
2. **Weekly Drawdown Limit**: Max $15.0\%$ total equity drawdown.
3. **Concurrent Exposure**: Maximum $5$ simultaneous open positions across portfolio; strictly max $1$ active position per symbol.
4. **Consecutive Loss Cooldown**: $3$ consecutive stop-loss hits on a single asset triggers a mandatory $12$-hour symbol suspension.
5. **Paper Trading Graduation Gate**: Live capital deployment requires $\ge 50$ closed paper trades with a win rate $\ge 55.0\%$.
