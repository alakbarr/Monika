import { describe, expect, it, vi } from 'vitest';
import { fireEvent, render, screen } from '@testing-library/react';
import { StrategyProfileGovernanceCard } from '../StrategyProfileGovernanceCard';

const EXPECTED_COUNCIL_RESET_RISK_KEYS = [
  'index_ibs_max_concurrent',
  'ai_council_max_concurrent',
  'ai_council_risk_percent_per_trade',
  'ai_council_use_judge_tier_sizing',
  'max_spread_to_tp_ratio',
  'group_position_limits',
  'index_overlap_policy',
  'sleeve_vol_parity_multipliers',
  'group_slot_decay_weights',
  'metals_trend_max_concurrent',
  'crypto_max_concurrent',
  'cppi_governor',
  'selective_vix_shield',
  'max_usd_exposure',
  'max_jpy_exposure',
];

describe('StrategyProfileGovernanceCard hardening', () => {
  it('preserves hybrid mode, sets quant_universe_file, resets all 15 council risk keys, and uses root paper_trading', () => {
    const initialRisk: Record<string, unknown> = { max_concurrent_positions: 28 };
    for (const key of EXPECTED_COUNCIL_RESET_RISK_KEYS) {
      initialRisk[key] = key === 'group_slot_decay_weights' ? { US_EQUITIES: [1.0, 0.88] } : 1;
    }

    let configState: Record<string, unknown> = {
      paper_trading: { enabled: true },
      trading: {
        strategy_profile: 'penta_multi_asset',
        decision_mode: 'hybrid',
        quant_universe_file: 'config/universes/old_universe.json',
        risk: initialRisk,
        edge_strategy: { strategies: {} },
      },
    };
    const setConfig = vi.fn((updater) => {
      configState = typeof updater === 'function' ? updater(configState) : updater;
    });

    const profiles = [
      {
        profile_id: 'hyper_fortress_9',
        short_name: 'Hyper Fortress 9',
        decision_mode: 'quant_profile',
        quant_universe_file: 'config/universes/us_equities_303.json',
        asset_universe: ['AAPL', 'XAUUSD'],
        risk: { max_concurrent_positions: 28 },
        strategies: { connors_rsi2_equity: { enabled: true } },
        expected_trades_per_year: '1,200',
        expected_win_rate_pct: '65%',
        expected_cagr_pct: '30%',
        expected_max_dd_pct: '8%',
      },
      {
        profile_id: 'no_universe_profile',
        short_name: 'No Universe',
        decision_mode: 'ai_only',
        asset_universe: ['EURUSD'],
        risk: { max_concurrent_positions: 4 },
        strategies: {},
        expected_trades_per_year: '100',
        expected_win_rate_pct: '55%',
        expected_cagr_pct: '12%',
        expected_max_dd_pct: '4%',
      },
    ];

    render(
      <StrategyProfileGovernanceCard
        canEdit={true}
        profilesInfo={{ active_profile: 'penta_multi_asset', decision_mode: 'hybrid', profiles } as never}
        getFieldValue={(path, fb) => {
          let cur: unknown = configState;
          for (const seg of path) {
            cur = cur && typeof cur === 'object' ? (cur as Record<string, unknown>)[seg] : undefined;
          }
          return cur !== undefined ? cur : fb;
        }}
        updateField={vi.fn()}
        setConfig={setConfig}
      />,
    );

    // Applying hyper_fortress_9 while in hybrid preserves hybrid, sets quant_universe_file, resets all 15 risk keys
    fireEvent.click(screen.getByRole('button', { name: /Hyper Fortress 9/i }));
    const tradingAfterHf9 = configState.trading as Record<string, unknown>;
    expect(tradingAfterHf9.strategy_profile).toBe('hyper_fortress_9');
    expect(tradingAfterHf9.decision_mode).toBe('hybrid');
    expect(tradingAfterHf9.quant_universe_file).toBe('config/universes/us_equities_303.json');
    expect(configState.paper_trading).toEqual({ enabled: true });
    expect('paper_trading' in tradingAfterHf9).toBe(false);

    const riskAfterHf9 = tradingAfterHf9.risk as Record<string, unknown>;
    for (const key of EXPECTED_COUNCIL_RESET_RISK_KEYS) {
      expect(key in riskAfterHf9).toBe(false);
    }

    // Applying a profile without quant_universe_file clears it to null while still preserving active decision_mode
    fireEvent.click(screen.getByRole('button', { name: /No Universe/i }));
    const tradingAfterNoUniv = configState.trading as Record<string, unknown>;
    expect(tradingAfterNoUniv.quant_universe_file).toBeNull();
    expect(tradingAfterNoUniv.decision_mode).toBe('hybrid');

    // Blank decision_mode falls back to the selected profile's default decision_mode
    configState = { trading: { decision_mode: '   ' } };
    fireEvent.click(screen.getByRole('button', { name: /Hyper Fortress 9/i }));
    expect((configState.trading as Record<string, unknown>).decision_mode).toBe('quant_profile');
  });
});
