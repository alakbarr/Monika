# Monika Hyper-Fortress 9 Architecture Specification

- **Status**: `Approved` (Owner approved 2026-12-21; certified `implementation_plan.md` V20 after 14 Goldfish passes)
- **Date**: 2026-12-21
- **Subsystem**: `core/config`, `domain/risk`, `domain/ports`, `infrastructure/ml`, `infrastructure/database`, `application/analysis/strategies`, `application/backtest`, `application/scheduler`, `frontend`

## 1. Purpose & Safety Invariants

Hyper-Fortress 9 upgrades Monika from 6 active sleeves (`penta_multi_asset`) to 9 orthogonal sleeves by hardening AI/ML/risk foundations and adding three causal, MT5-ready strategies (`E8`, `E5`, `E3`) under the Mechanical Fortress:

- **Paper trading default preserved** (`paper_trading.enabled: true`).
- **Fail-closed everywhere**: missing/non-finite/stale `VIX3M`, live `hwm_nav`, `lot_size`, MT5 `history_deals_get`, shortability/margin, or Track 1 `E8` squeeze telemetry reject or throttle defensively.
- **No split-brain**: single-proposal and batch concentration gates compute `group_counts` and pairwise correlations leg-scoped while computing `net_usd_exposure` and `net_jpy_exposure` portfolio-wide across all open positions.
- **Graduated Live Ramp**: Mode 1 Safe (`dd_floor_pct=20.0`, `max_boost_multiplier=1.45`) -> Mode 2 Balanced (`23.0% / 1.55x` after 60d paper) -> Mode 3 Max (`25.0% / 1.60x` after 90d live `Sharpe >= 2.0`).

## 2. Core Architectural Changes

1. **TimesFM 4-Expert Pool**: `LogRet` (symmetric averaging) + Jensen-corrected `YZ` (z-norm, edge pad, intraday UTC cyclical covariates) + `CrossYZ` + econometric `EWMA`, with exact Lagrange-shift capped-simplex projection (`[0.05, 0.70]`), legacy 3-weight expansion, and horizon-safe ACI deduplication.
2. **Decision Model Fabric**: Official `gemini-helium-*` ACP IDs, `gemini-decision-2` / `gemini-3.5-flash-lite` defaults, uniform `zero_based_score=True`, System One launch pacing + key sanitization, and 4 wired live signals (`_noul_probs`, `should_tighten_stop` + stops-level guard, trigger uncertainty suppression, and `is_score_uncertain`).
3. **Selective VIX/VIX3M Shield & CPPI Hardening**: Out-of-transaction MT5 deal RPC in `cppi_nav_sync.py` (fail-closed `None` sentinel), live `hwm_nav=None` fallback, 24/7 crypto Friday-cap exemption, and pure `evaluate_selective_vix_shield` plumbed via `VixTermStructurePort` covering only mean-reversion US equity/index sleeves (`S1`, `S2`, `S5_LONG`).
4. **Three New Orthogonal Sleeves (`E8`, `E5`, `E3`)**:
   - `equity_gap_fade_bear_short` (`E8`): US equities bearish gap-fade short (`09:30–09:38 ET`, mandatory Track 1 `has_short_squeeze_catalyst` fail-closed veto, `EQ_EARN ±24h` blackout, MT5 `trade_mode` & `order_calc_margin` guards, same-symbol opposite-direction mutual exclusion across all 4 seams).
   - `fx_yield_carry_jpy` (`E5`): 7 JPY pairs D1 yield-carry trend (`MacroDataPort.get_treasury_yields` DESC->date-dedup->ASC, `exempt_news_close: true`, `d1_atr_trail`).
   - `crypto_asymmetric_trend` (`E3`): `BTCUSD/ETHUSD/SOLUSD` long-only D1 multi-EMA trend (pip-converted friction check, 24/7 Friday-cap exemption, `d1_atr_trail` with `max_hold_calendar_days=45`).
5. **Phase-5 Roadmap (Deferred)**: Multi-venue `IBKR` `BrokerPort` extension, `E1 Macro All-Weather RP`, `E2 Keller BAA Canary`, and `CryptoSpot` remain outside this release pending 30–60d paper evidence.
