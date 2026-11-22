import { describe, it, expect, vi, beforeEach } from 'vitest';
import { render, screen, fireEvent, waitFor } from '@testing-library/react';
import { ManualOrderDrawer } from '../ui/ManualOrderDrawer';
import { api } from '../../lib/api';

vi.mock('../../lib/soundEffects', () => ({
  sounds: {
    getMuted: () => true,
    toggleMute: () => true,
    playClick: vi.fn(),
    playAlert: vi.fn(),
  },
}));

describe('ManualOrderDrawer fail-closed preview and token regressions', () => {
  beforeEach(() => {
    vi.restoreAllMocks();
  });

  it('disables submit when risk_gate_allowed is false and resets preview on error', async () => {
    const previewSpy = vi
      .spyOn(api, 'previewManualOrder')
      .mockResolvedValueOnce({
        risk_gate_allowed: false,
        risk_gate_reason: 'Daily drawdown cap exceeded',
        preview_token: 'tok-blocked',
        expires_at: '2099-01-01T00:00:00Z',
        estimated_risk_usd: 150,
        estimated_reward_usd: 300,
        rr_ratio: 2.0,
      } as never)
      .mockRejectedValueOnce(new Error('Preview server unreachable'));

    render(<ManualOrderDrawer isOpen={true} onClose={vi.fn()} initialSymbol="EURUSD" />);

    const submitBtn = screen.getByRole('button', { name: /SUBMIT BUY/i });
    expect(submitBtn).toBeDisabled();

    await waitFor(() => {
      expect(previewSpy).toHaveBeenCalledTimes(1);
    });
    expect(submitBtn).toBeDisabled();

    // Change volume to trigger second preview which rejects and must clear preview
    const volBtn = screen.getByRole('button', { name: '0.5' });
    fireEvent.click(volBtn);

    await waitFor(() => {
      expect(previewSpy).toHaveBeenCalledTimes(2);
    });
    expect(await screen.findByText(/Preview server unreachable/i)).toBeInTheDocument();
    expect(submitBtn).toBeDisabled();
  });

  it('enables submit when risk_gate_allowed is true and forwards preview_token to submitManualOrder', async () => {
    vi.spyOn(api, 'previewManualOrder').mockResolvedValueOnce({
      risk_gate_allowed: true,
      risk_gate_reason: null,
      preview_token: 'tok-valid-999',
      expires_at: '2099-01-01T00:00:00Z',
      estimated_risk_usd: 50,
      estimated_reward_usd: 150,
      rr_ratio: 3.0,
      sl_distance_pips: 20,
      tp_distance_pips: 60,
    } as never);

    const submitSpy = vi.spyOn(api, 'submitManualOrder').mockResolvedValueOnce({
      status: 'success',
      ticket: 123456,
    } as never);

    render(<ManualOrderDrawer isOpen={true} onClose={vi.fn()} initialSymbol="EURUSD" />);

    const submitBtn = screen.getByRole('button', { name: /SUBMIT BUY/i });
    await waitFor(() => {
      expect(submitBtn).toBeEnabled();
    });

    fireEvent.click(submitBtn);

    await waitFor(() => {
      expect(submitSpy).toHaveBeenCalledWith(
        expect.objectContaining({
          symbol: 'EURUSD',
          direction: 'buy',
          preview_token: 'tok-valid-999',
          token_expires_at: '2099-01-01T00:00:00Z',
        })
      );
    });
  });
});
