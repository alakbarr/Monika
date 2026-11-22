import { describe, it, expect, vi, beforeEach } from 'vitest';
import { render, screen, waitFor } from '@testing-library/react';
import { BacktestPanel } from '../panels/BacktestPanel';
import { api } from '../../lib/api';

describe('BacktestPanel percentage scaling regression', () => {
  beforeEach(() => {
    vi.restoreAllMocks();
  });

  it('renders win_rate_pct and max_drawdown_pct without 100x inflation', async () => {
    vi.spyOn(api, 'backtestRuns').mockResolvedValue({
      runs: [
        {
          id: 77,
          mode: 'full',
          status: 'completed',
          start_date: '2026-10-01T00:00:00Z',
          end_date: '2026-10-31T00:00:00Z',
          initial_equity: 10000,
          final_equity: 12450,
          win_rate_pct: 58.5,
          max_drawdown_pct: 4.2,
          sharpe_ratio: 1.85,
          total_trades: 42,
        },
      ],
    } as never);

    vi.spyOn(api, 'backtestRunDetails').mockResolvedValue({
      run: {
        id: 77,
        mode: 'full',
        initial_equity: 10000,
        final_equity: 12450,
        win_rate_pct: 58.5,
        max_drawdown_pct: 4.2,
      },
      trades: [],
      trades_count: 0,
    } as never);

    render(<BacktestPanel />);

    await waitFor(() => {
      expect(screen.getByText('58.5%')).toBeInTheDocument();
    });
    expect(screen.getByText('4.2%')).toBeInTheDocument();
    expect(screen.queryByText('5850.0%')).not.toBeInTheDocument();
    expect(screen.queryByText('420.0%')).not.toBeInTheDocument();
  });
});
