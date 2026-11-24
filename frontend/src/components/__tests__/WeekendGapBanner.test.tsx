import { afterEach, beforeEach, describe, expect, it, vi } from 'vitest';
import { act, fireEvent, render, screen } from '@testing-library/react';
import { WeekendGapBanner } from '../ui/WeekendGapBanner';
import { useDashboardStore } from '../../store/dashboardStore';
import { api } from '../../lib/api';

const openPositions = [
  { id: 1, mt5_ticket: 111, symbol: 'EURUSD', direction: 'buy', volume: 0.2, floating_pnl: 40, status: 'open' },
  { id: 2, symbol: 'XAUUSD', direction: 'sell', volume: 0, status: 'open' },
  { id: 3, symbol: 'BTCUSD', direction: 'buy', volume: 0.5, floating_pnl: 100, status: 'open' }, // crypto ignored
  { id: 4, symbol: 'GBPUSD', direction: 'buy', volume: 0.1, status: 'closed' }, // closed ignored
];

describe('WeekendGapBanner', () => {
  let fetchQuickMock: ReturnType<typeof vi.fn>;

  beforeEach(() => {
    vi.useFakeTimers();
    vi.restoreAllMocks();
    fetchQuickMock = vi.fn().mockResolvedValue(undefined);
    useDashboardStore.setState({
      positions: openPositions as never,
      fetchQuick: fetchQuickMock as unknown as () => Promise<void>,
    });
  });

  afterEach(() => {
    vi.useRealTimers();
  });

  it('returns null on weekdays (Mon-Thu), Sunday >=21:00 UTC, or when no open non-crypto positions exist', () => {
    // Wednesday 12:00 UTC -> renders null, 60s interval updates clock
    vi.setSystemTime(new Date('2026-11-25T12:00:00Z'));
    const { container, rerender } = render(<WeekendGapBanner />);
    expect(container.firstChild).toBeNull();
    act(() => {
      vi.advanceTimersByTime(60_000);
    });

    // Sunday 21:30 UTC (markets reopened)
    vi.setSystemTime(new Date('2026-11-22T21:30:00Z'));
    rerender(<WeekendGapBanner />);
    expect(container.firstChild).toBeNull();

    // Only crypto / closed positions -> empty nonCryptoPositions
    useDashboardStore.setState({
      positions: [openPositions[2], openPositions[3]] as never,
    });
    vi.setSystemTime(new Date('2026-11-27T18:00:00Z'));
    rerender(<WeekendGapBanner />);
    expect(container.firstChild).toBeNull();
  });

  it('renders Friday pre-close countdown (non-urgent >=2h and urgent <2h), snoozes, and flattens positions', async () => {
    // Friday 17:00 UTC (4h before 21:00 UTC -> non-urgent)
    vi.setSystemTime(new Date('2026-11-27T17:00:00Z'));
    render(<WeekendGapBanner />);
    expect(screen.getByText(/FRIDAY CLOSE PROTOCOL/i)).toBeInTheDocument();
    expect(screen.getByText(/03h 59m 59s/i)).toBeInTheDocument();
    expect(screen.getByText(/2 non-crypto position\(s\)/i)).toBeInTheDocument();

    // Advance 1s to verify 1s active-window ticker
    act(() => {
      vi.advanceTimersByTime(1000);
    });
    expect(screen.getByText(/03h 59m 58s/i)).toBeInTheDocument();

    // Open confirm modal, verify details, cancel
    fireEvent.click(screen.getByRole('button', { name: /FLATTEN NON-CRYPTO \(2\)/i }));
    expect(screen.getByText(/CONFIRM WEEKEND GAP FLATTEN/i)).toBeInTheDocument();
    fireEvent.click(screen.getByRole('button', { name: 'CANCEL' }));
    expect(screen.queryByText(/CONFIRM WEEKEND GAP FLATTEN/i)).not.toBeInTheDocument();

    // Partial failure when closing 2 positions
    const closeSpy = vi
      .spyOn(api, 'closePosition')
      .mockResolvedValueOnce({ status: 'ok' } as never)
      .mockRejectedValueOnce(new Error('Broker timeout'));
    fireEvent.click(screen.getByRole('button', { name: /FLATTEN NON-CRYPTO \(2\)/i }));
    fireEvent.click(screen.getByRole('button', { name: 'CONFIRM FLATTEN' }));
    await act(async () => {
      await Promise.resolve();
      await Promise.resolve();
    });
    expect(closeSpy).toHaveBeenCalledTimes(2);
    expect(screen.getByText('Flattened 1 position(s). 1 failed to close.')).toBeInTheDocument();
    expect(fetchQuickMock).toHaveBeenCalledTimes(1);

    // Dismiss feedback banner
    fireEvent.click(screen.getByText('✕'));
    expect(screen.queryByText(/Flattened 1 position/i)).not.toBeInTheDocument();

    // All succeed
    closeSpy.mockResolvedValue({ status: 'ok' } as never);
    fireEvent.click(screen.getByRole('button', { name: /FLATTEN NON-CRYPTO \(2\)/i }));
    fireEvent.click(screen.getByRole('button', { name: 'CONFIRM FLATTEN' }));
    await act(async () => {
      await Promise.resolve();
      await Promise.resolve();
    });
    expect(screen.getByText('Successfully flattened all 2 non-crypto position(s).')).toBeInTheDocument();

    // Outer catch branch when fetchQuick throws
    fetchQuickMock.mockRejectedValueOnce(new Error('Refresh error'));
    fireEvent.click(screen.getByRole('button', { name: /FLATTEN NON-CRYPTO \(2\)/i }));
    fireEvent.click(screen.getByRole('button', { name: 'CONFIRM FLATTEN' }));
    await act(async () => {
      await Promise.resolve();
      await Promise.resolve();
    });
    expect(screen.getByText('Partial or failed close: Refresh error')).toBeInTheDocument();

    fetchQuickMock.mockRejectedValueOnce('non-error');
    fireEvent.click(screen.getByRole('button', { name: /FLATTEN NON-CRYPTO \(2\)/i }));
    fireEvent.click(screen.getByRole('button', { name: 'CONFIRM FLATTEN' }));
    await act(async () => {
      await Promise.resolve();
      await Promise.resolve();
    });
    expect(screen.getByText('Partial or failed close: Network error')).toBeInTheDocument();

    // Snooze hides banner for 1h
    fireEvent.click(screen.getByRole('button', { name: /SNOOZE 1H/i }));
    expect(screen.queryByText(/FRIDAY CLOSE PROTOCOL/i)).not.toBeInTheDocument();
  });

  it('renders urgent state (<2h to close) and MARKET CLOSED state over weekend', () => {
    // Friday 20:00 UTC -> < 2h urgent
    vi.setSystemTime(new Date('2026-11-27T20:00:00Z'));
    const { rerender } = render(<WeekendGapBanner />);
    expect(screen.getByText(/00h 59m 59s/i)).toBeInTheDocument();

    // Saturday 12:00 UTC -> MARKET CLOSED
    vi.setSystemTime(new Date('2026-11-28T12:00:00Z'));
    rerender(<WeekendGapBanner />);
    act(() => {
      vi.advanceTimersByTime(1000);
    });
    expect(screen.getByText(/MARKETS CLOSED/i)).toBeInTheDocument();
    expect(screen.getByText(/MARKET CLOSED \(REOPENS SUN 21:00 UTC\)/i)).toBeInTheDocument();

    // Friday 22:00 UTC and Sunday 12:00 UTC -> MARKET CLOSED
    vi.setSystemTime(new Date('2026-11-27T22:00:00Z'));
    rerender(<WeekendGapBanner />);
    act(() => {
      vi.advanceTimersByTime(1000);
    });
    expect(screen.getByText(/MARKETS CLOSED/i)).toBeInTheDocument();

    vi.setSystemTime(new Date('2026-11-29T12:00:00Z'));
    rerender(<WeekendGapBanner />);
    act(() => {
      vi.advanceTimersByTime(1000);
    });
    expect(screen.getByText(/MARKETS CLOSED/i)).toBeInTheDocument();
  });
});
