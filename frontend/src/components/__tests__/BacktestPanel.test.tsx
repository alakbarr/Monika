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

  it('renders in-progress runs and open trades with nullable metrics safely', async () => {
    vi.spyOn(api, 'backtestRuns').mockResolvedValue({
      runs: [
        {
          id: 1060,
          mode: 'full',
          start_date: '2026-10-01T00:00:00Z',
          end_date: '2026-10-30T00:00:00Z',
          initial_equity: 10000,
          final_equity: null,
          total_trades: null,
          win_rate_pct: null,
          profit_factor: null,
          sharpe_ratio: null,
          max_drawdown_pct: null,
        },
      ],
    } as never);

    vi.spyOn(api, 'backtestRunDetails').mockResolvedValue({
      run: {
        id: 1060,
        mode: 'full',
        initial_equity: 10000,
        final_equity: null,
        total_trades: null,
        win_rate_pct: null,
        profit_factor: null,
        sharpe_ratio: null,
        max_drawdown_pct: null,
      },
      trades: [
        {
          id: 1,
          symbol: 'XAUUSD',
          direction: 'buy',
          entry_time: '2026-10-15T10:00:00Z',
          entry_price: 2650.0,
          exit_time: null,
          exit_price: null,
          exit_reason: null,
          pnl_pips: null,
          pnl_pct: null,
          executed_lots: null,
          confidence: null,
          rationale: null,
        },
        {
          id: 2,
          symbol: 'EURUSD',
          direction: 'sell',
          entry_time: '2026-10-16T10:00:00Z',
          entry_price: 1.09,
          exit_time: '2026-10-16T14:00:00Z',
          exit_price: 1.085,
          exit_reason: 'tp_hit',
          pnl_pips: 50,
          pnl_pct: 1.2,
          executed_lots: 0.2,
          confidence: 0.8,
          rationale: 'Clean trend follow',
        },
      ],
      trades_count: 2,
    } as never);

    render(<BacktestPanel />);

    await waitFor(() => {
      expect(screen.getByText('In Progress')).toBeInTheDocument();
      expect(screen.getByText('XAUUSD')).toBeInTheDocument();
      expect(screen.getByText('tp_hit')).toBeInTheDocument();
    });
  });
});
