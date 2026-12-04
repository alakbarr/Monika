import { describe, it, expect, vi, beforeEach } from 'vitest';
import { render, screen, waitFor } from '@testing-library/react';
import { RiskPanel } from '../panels/RiskPanel';
import { useDashboardStore } from '../../store/dashboardStore';
import { api } from '../../lib/api';

vi.mock('../../lib/soundEffects', () => ({
  sounds: {
    getMuted: () => true,
    toggleMute: () => true,
    playClick: vi.fn(),
    playAlert: vi.fn(),
  },
}));

describe('RiskPanel fail-closed and permanent emergency halt regressions', () => {
  beforeEach(() => {
    vi.restoreAllMocks();
    vi.spyOn(api, 'riskScorecard').mockResolvedValue(null as never);
    vi.spyOn(api, 'riskCorrelationMatrix').mockResolvedValue(null as never);
  });

  it('keeps #risk-emergency-halt-btn mounted and enabled even when trading is already paused', async () => {
    useDashboardStore.setState({
      overview: {
        agent_status: 'paused',
        trading_paused: true,
        pause_reason: 'Daily drawdown cap reached',
        daily_pnl_pct: -2.1,
        vix: 18,
      } as unknown as ReturnType<typeof useDashboardStore.getState>['overview'],
      riskState: {
        trading_paused: true,
        max_risk_pct: 1.0,
        total_open_risk_pct: 0.0,
        daily_pnl_pct: -2.1,
        margin_usage_pct: 10.0,
        consecutive_losses: 1,
        max_consecutive_losses: 3,
        max_daily_drawdown_pct: 3.0,
        max_positions: 5,
      } as unknown as ReturnType<typeof useDashboardStore.getState>['riskState'],
      positions: [],
      fetchAll: vi.fn().mockResolvedValue(undefined),
    });

    const { container } = render(<RiskPanel />);
    const haltBtn = container.querySelector('#risk-emergency-halt-btn') as HTMLButtonElement | null;
    expect(haltBtn).not.toBeNull();
    expect(haltBtn).toBeEnabled();
    expect(screen.getByRole('button', { name: /resume trading/i })).toBeInTheDocument();
    await waitFor(() => {
      expect(api.riskScorecard).toHaveBeenCalled();
    });
  });

  it('renders UNVERIFIED fail-closed state instead of green NOMINAL when riskState is null', async () => {
    useDashboardStore.setState({
      overview: null,
      riskState: null,
      positions: [],
      fetchAll: vi.fn().mockResolvedValue(undefined),
    });

    render(<RiskPanel />);
    expect(screen.getByText(/TELEMETRY OFFLINE · RISK UNVERIFIED/i)).toBeInTheDocument();
    expect(screen.getByRole('alert')).toHaveTextContent(/TELEMETRY OFFLINE — RISK UNVERIFIED/i);
    expect(screen.getAllByText('UNVERIFIED').length).toBeGreaterThanOrEqual(4);
    expect(screen.queryByText(/GUARDIAN ARMED · NOMINAL/i)).not.toBeInTheDocument();
    await waitFor(() => {
      expect(api.riskScorecard).toHaveBeenCalled();
    });
  });

  it('sorts failing scorecard checks first, uses dynamic check count title, and includes active position symbols', async () => {
    vi.spyOn(api, 'riskScorecard').mockResolvedValue({
      symbol: 'US500',
      passed_count: 24,
      total_checks: 26,
      pass_rate_pct: 92.3,
      checks: {
        daily_trade_count: { passed: true, reason: 'daily_paper_trades=0/30' },
        news_blackout_fail: { passed: false, reason: 'CPI window active' },
      },
    } as never);
    vi.spyOn(api, 'riskCorrelationMatrix').mockResolvedValue({
      status: 'normal',
      portfolio_heat: 0.01,
      symbols: ['US500', 'GBPAUD'],
      matrix: { US500: { US500: 1, GBPAUD: -0.68 }, GBPAUD: { US500: -0.68, GBPAUD: 1 } },
      correlated_pairs: [{ pair: 'GBPAUD/US500', correlation: -0.68 }],
    } as never);

    useDashboardStore.setState({
      overview: { agent_status: 'running', trading_paused: false, daily_pnl_pct: 0, vix: 20.4 } as never,
      riskState: {
        trading_paused: false,
        max_risk_pct: 1.5,
        total_open_risk_pct: 0.1,
        daily_pnl_pct: 0,
        margin_usage_pct: 0,
        margin_level_pct: 0,
        consecutive_losses: 0,
        max_consecutive_losses: 3,
        max_daily_drawdown_pct: 5,
        max_positions: 17,
      } as never,
      positions: [
        { id: 1, status: 'open', symbol: 'US500' },
        { id: 2, status: 'open' },
      ] as never,
      fetchAll: vi.fn().mockResolvedValue(undefined),
    });

    const { container } = render(<RiskPanel />);
    await waitFor(() => {
      expect(screen.getByText('26-POINT DETERMINISTIC RISK GATE SCORECARD · US500')).toBeInTheDocument();
    });
    expect(screen.getByText(/Hard Stop 5.0%/i)).toBeInTheDocument();
    expect(screen.getByRole('button', { name: 'US500' })).toBeInTheDocument();
    expect(screen.getByRole('button', { name: 'GBPAUD' })).toBeInTheDocument();
    const failCardIdx = container.innerHTML.indexOf('news_blackout_fail');
    const passCardIdx = container.innerHTML.indexOf('daily_trade_count');
    expect(failCardIdx).toBeGreaterThan(-1);
    expect(failCardIdx).toBeLessThan(passCardIdx);
  });
});
