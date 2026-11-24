import { afterEach, beforeEach, describe, expect, it, vi } from 'vitest';
import { act, fireEvent, render, screen } from '@testing-library/react';
import { ApprovalModal, type TradeApprovalRequest } from '../ui/ApprovalModal';

const fullRequest: TradeApprovalRequest = {
  id: 'apr-101',
  symbol: 'XAUUSD',
  direction: 'buy',
  volume: 0.25,
  entry_price: 2650,
  sl: 2640,
  tp: 2680,
  risk_usd: 250,
  risk_pct: 1.25,
  confluence_score: 88,
  debate_verdict: 'Strong bullish FVG alignment.',
  ttl_seconds: 35,
};

describe('ApprovalModal', () => {
  beforeEach(() => {
    vi.useFakeTimers();
    vi.restoreAllMocks();
  });

  afterEach(() => {
    vi.useRealTimers();
  });

  it('renders null when closed or request is null', () => {
    const { rerender } = render(
      <ApprovalModal
        isOpen={false}
        request={fullRequest}
        onAllowOnce={vi.fn()}
        onAllowSession={vi.fn()}
        onDeny={vi.fn()}
        onClose={vi.fn()}
      />,
    );
    expect(screen.queryByRole('dialog')).not.toBeInTheDocument();

    rerender(
      <ApprovalModal
        isOpen={true}
        request={null}
        onAllowOnce={vi.fn()}
        onAllowSession={vi.fn()}
        onDeny={vi.fn()}
        onClose={vi.fn()}
      />,
    );
    expect(screen.queryByRole('dialog')).not.toBeInTheDocument();
  });

  it('supports button actions, keyboard shortcuts (1/2/3/Esc), input guard, and SELL/minimal fields', () => {
    const onAllowOnce = vi.fn();
    const onAllowSession = vi.fn();
    const onDeny = vi.fn();
    const onClose = vi.fn();

    const { rerender } = render(
      <ApprovalModal
        isOpen={true}
        request={fullRequest}
        onAllowOnce={onAllowOnce}
        onAllowSession={onAllowSession}
        onDeny={onDeny}
        onClose={onClose}
      />,
    );

    expect(screen.getByText('XAUUSD')).toBeInTheDocument();
    expect(screen.getByText('1 : 3.00')).toBeInTheDocument();
    expect(screen.getByText('88%')).toBeInTheDocument();
    expect(screen.getByText('Strong bullish FVG alignment.')).toBeInTheDocument();
    expect(screen.getByText('Expires in 35s')).toBeInTheDocument();

    // Buttons
    fireEvent.click(screen.getByRole('button', { name: /\[1\] ALLOW ONCE/i }));
    fireEvent.click(screen.getByRole('button', { name: /\[2\] ALLOW SESSION/i }));
    fireEvent.click(screen.getByRole('button', { name: /\[3 \/ ESC\] DENY/i }));
    expect(onAllowOnce).toHaveBeenCalledWith('apr-101');
    expect(onAllowSession).toHaveBeenCalledWith('apr-101');
    expect(onDeny).toHaveBeenCalledWith('apr-101');

    // Keyboard shortcuts 1, 2, 3, Escape, unrelated key, and ignored when target is INPUT
    fireEvent.keyDown(window, { key: '1' });
    fireEvent.keyDown(window, { key: '2' });
    fireEvent.keyDown(window, { key: '3' });
    fireEvent.keyDown(window, { key: 'Escape' });
    fireEvent.keyDown(window, { key: 'a' });

    const input = document.createElement('input');
    document.body.appendChild(input);
    fireEvent.keyDown(input, { key: '1' });
    input.remove();

    expect(onAllowOnce).toHaveBeenCalledTimes(2);
    expect(onAllowSession).toHaveBeenCalledTimes(2);
    expect(onDeny).toHaveBeenCalledTimes(3);

    // Close icon button
    const buttons = screen.getAllByRole('button');
    fireEvent.click(buttons[0]);
    expect(onClose).toHaveBeenCalledTimes(1);

    // Minimal SELL request (no ttl_seconds, no sl/tp, no risk_usd/pct, reason instead of debate_verdict)
    rerender(
      <ApprovalModal
        isOpen={true}
        request={{
          id: 'apr-202',
          symbol: 'EURUSD',
          direction: 'sell',
          volume: 0.1,
          reason: 'Fallback reason text',
        }}
        onAllowOnce={onAllowOnce}
        onAllowSession={onAllowSession}
        onDeny={onDeny}
        onClose={onClose}
      />,
    );
    expect(screen.getByText('SELL')).toBeInTheDocument();
    expect(screen.getByText('Expires in 120s')).toBeInTheDocument();
    expect(screen.getByText('Fallback reason text')).toBeInTheDocument();
  });

  it('counts down TTL and auto-denies when countdown reaches zero', () => {
    const onDeny = vi.fn();
    render(
      <ApprovalModal
        isOpen={true}
        request={{ ...fullRequest, id: 'apr-ttl', ttl_seconds: 3 }}
        onAllowOnce={vi.fn()}
        onAllowSession={vi.fn()}
        onDeny={onDeny}
        onClose={vi.fn()}
      />,
    );

    expect(screen.getByText('Expires in 3s')).toBeInTheDocument();

    act(() => {
      vi.advanceTimersByTime(1000);
    });
    expect(screen.getByText('Expires in 2s')).toBeInTheDocument();

    act(() => {
      vi.advanceTimersByTime(1000);
    });
    expect(screen.getByText('Expires in 1s')).toBeInTheDocument();

    act(() => {
      vi.advanceTimersByTime(1000);
    });
    act(() => {
      vi.advanceTimersByTime(1);
    });
    expect(onDeny).toHaveBeenCalledWith('apr-ttl');
  });
});
