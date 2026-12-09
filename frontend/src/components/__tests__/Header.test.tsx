import { describe, it, expect, vi, beforeEach } from 'vitest';
import { render, screen, fireEvent, waitFor, act } from '@testing-library/react';
import { Header } from '../layout/Header';
import { useDashboardStore, deriveExecutionMode } from '../../store/dashboardStore';
import { api } from '../../lib/api';

vi.mock('../../lib/soundEffects', () => ({
  sounds: {
    getMuted: () => true,
    toggleMute: () => true,
    getSettings: () => ({ muted: true, volume: 0.65, cues: { click: true, alert: true, trade: true } }),
    subscribe: () => () => {},
    playClick: vi.fn(),
    playAlert: vi.fn(),
  },
}));

describe('Header safety and execution mode regressions', () => {
  beforeEach(() => {
    vi.restoreAllMocks();
    useDashboardStore.setState({
      overview: {
        agent_status: 'running',
        paper_trading: true,
        trading_paused: false,
        daily_pnl_usd: 0,
        daily_pnl_pct: 0,
        open_positions_count: 1,
        equity: 10000,
        balance: 10000,
      } as unknown as ReturnType<typeof useDashboardStore.getState>['overview'],
      health: {
        status: 'ok',
        db_connected: true,
        mt5_connected: true,
        llm_api_available: true,
        active_llm_providers: ['openrouter'],
        dead_letter_count: 0,
      } as unknown as ReturnType<typeof useDashboardStore.getState>['health'],
      riskState: {
        trading_paused: false,
        paper_trading: true,
      } as unknown as ReturnType<typeof useDashboardStore.getState>['riskState'],
      paperStats: { total_trades: 12 } as unknown as ReturnType<typeof useDashboardStore.getState>['paperStats'],
      positions: [],
      wsConnected: true,
      isAuthenticated: true,
      fetchAll: vi.fn().mockResolvedValue(undefined),
    });
  });

  it('surfaces a visible red alert when emergency kill-switch fails instead of silently swallowing errors', async () => {
    vi.spyOn(api, 'ensureLocalSession').mockResolvedValueOnce('tok');
    vi.spyOn(api, 'emergencyKill').mockRejectedValueOnce(new Error('503 Gateway Timeout'));

    render(<Header />);

    const haltBtn = screen.getByRole('button', { name: /emergency halt/i });
    fireEvent.click(haltBtn);

    const confirmBtn = await screen.findByRole('button', { name: /liquidate & halt now/i });
    fireEvent.click(confirmBtn);

    const alert = await screen.findByRole('alert');
    expect(alert).toHaveTextContent(/EMERGENCY HALT FAILED: 503 Gateway Timeout/i);
  });

  it('renders PAPER mode pill by default and LIVE mode pill when execution mode is live', async () => {
    const { rerender } = render(<Header />);
    expect(screen.getByText(/◆ PAPER/i)).toBeInTheDocument();
    expect(deriveExecutionMode(useDashboardStore.getState().overview, useDashboardStore.getState().riskState)).toBe('PAPER');

    act(() => {
      useDashboardStore.setState({
        overview: {
          agent_status: 'running',
          is_live: true,
          is_paper: false,
          trading_paused: false,
        } as unknown as ReturnType<typeof useDashboardStore.getState>['overview'],
        riskState: {
          trading_paused: false,
          is_paper: false,
        } as unknown as ReturnType<typeof useDashboardStore.getState>['riskState'],
      });
    });
    rerender(<Header />);

    await waitFor(() => {
      expect(screen.getByText(/■ LIVE/i)).toBeInTheDocument();
    });
    expect(deriveExecutionMode(useDashboardStore.getState().overview, useDashboardStore.getState().riskState)).toBe('LIVE');
  });
});
