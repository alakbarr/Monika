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
});
