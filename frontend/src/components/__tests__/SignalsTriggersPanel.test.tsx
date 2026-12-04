import { describe, it, expect, vi, beforeEach } from 'vitest';
import { render, screen, fireEvent, waitFor } from '@testing-library/react';
import { SignalsTriggersPanel } from '../panels/SignalsTriggersPanel';
import { api } from '../../lib/api';

describe('SignalsTriggersPanel zero-executed and approve confirmation regressions', () => {
  beforeEach(() => {
    vi.restoreAllMocks();
  });

  it('displays executed_count 0 accurately instead of falling back to total, and gates APPROVE behind ConfirmModal', async () => {
    vi.spyOn(api, 'mt5Signals').mockResolvedValue({
      items: [
        {
          id: 1,
          symbol: 'EURUSD',
          action: 'BUY',
          status: 'pending',
          created_at: '2026-11-22T10:00:00Z',
        },
      ],
      total: 12,
      executed_count: 0,
    } as never);

    vi.spyOn(api, 'triggers').mockResolvedValue({
      items: [
        {
          id: 99,
          trigger_type: 'price_above',
          asset_analysis_id: 7,
          status: 'pending',
          condition: '{"symbol":"EURUSD","target_price":1.095}',
          created_at: '2026-11-22T10:00:00Z',
          fired_at: null,
        },
      ],
      total: 1,
    } as never);

    vi.spyOn(api, 'orders').mockResolvedValue([] as never);
    const approveSpy = vi.spyOn(api, 'approveTrade').mockResolvedValue({ status: 'ok' } as never);

    render(<SignalsTriggersPanel />);

    await waitFor(() => {
      expect(screen.getByText(/0 of 12 signals filled in MT5/i)).toBeInTheDocument();
    });
    expect(screen.getByText('0.0%')).toBeInTheDocument();
    expect(screen.queryByText(/12 of 12 signals filled in MT5/i)).not.toBeInTheDocument();

    const approveBtn = screen.getByRole('button', { name: 'Approve' });
    fireEvent.click(approveBtn);

    expect(approveSpy).not.toHaveBeenCalled();
    expect(await screen.findByText(/CONFIRM TRADE TRIGGER APPROVAL/i)).toBeInTheDocument();

    const confirmBtn = screen.getByRole('button', { name: /APPROVE & EXECUTE/i });
    fireEvent.click(confirmBtn);

    await waitFor(() => {
      expect(approveSpy).toHaveBeenCalledWith(99);
    });
  });
});
