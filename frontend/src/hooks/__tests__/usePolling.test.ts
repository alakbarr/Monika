import { afterEach, beforeEach, describe, expect, it, vi } from 'vitest';
import { act, renderHook } from '@testing-library/react';
import { usePolling } from '../usePolling';
import { useDashboardStore } from '../../store/dashboardStore';
import { NODE_CHANGED_EVENT, nodeRegistry } from '../../lib/nodeRegistry';

describe('usePolling', () => {
  let fetchAllMock: ReturnType<typeof vi.fn>;
  let fetchQuickMock: ReturnType<typeof vi.fn>;

  beforeEach(() => {
    vi.useFakeTimers();
    Object.defineProperty(document, 'hidden', { configurable: true, value: false });
    fetchAllMock = vi.fn().mockResolvedValue(undefined);
    fetchQuickMock = vi.fn().mockResolvedValue(undefined);
    useDashboardStore.setState({
      fetchAll: fetchAllMock as unknown as () => Promise<void>,
      fetchQuick: fetchQuickMock as unknown as () => Promise<void>,
      wsConnected: false,
    });
  });

  afterEach(() => {
    vi.useRealTimers();
    vi.restoreAllMocks();
    Object.defineProperty(document, 'hidden', { configurable: true, value: false });
  });

  it('runs initial fetchAll once, polls quick/full on intervals, and backs off when WS is connected', async () => {
    const { rerender, unmount } = renderHook(
      ({ q, f }: { q: number; f: number }) => usePolling(q, f),
      { initialProps: { q: 5_000, f: 60_000 } },
    );

    expect(fetchAllMock).toHaveBeenCalledTimes(1);
    expect(fetchQuickMock).toHaveBeenCalledTimes(0);

    // Rerender does not re-trigger initial fetchAll because mounted ref is true
    rerender({ q: 5_000, f: 60_000 });
    expect(fetchAllMock).toHaveBeenCalledTimes(1);

    // Quick interval fires at 5s when WS disconnected
    await vi.advanceTimersByTimeAsync(5_000);
    expect(fetchQuickMock).toHaveBeenCalledTimes(1);

    // Full interval fires at 60s
    await vi.advanceTimersByTimeAsync(55_000);
    expect(fetchAllMock).toHaveBeenCalledTimes(2);

    // Connecting WebSocket lengthens quick refresh to 30s heartbeat
    await act(async () => {
      useDashboardStore.setState({ wsConnected: true });
      rerender({ q: 5_000, f: 60_000 });
    });

    const quickCallsBefore = fetchQuickMock.mock.calls.length;
    await vi.advanceTimersByTimeAsync(10_000);
    expect(fetchQuickMock).toHaveBeenCalledTimes(quickCallsBefore);

    await vi.advanceTimersByTimeAsync(20_000);
    expect(fetchQuickMock).toHaveBeenCalledTimes(quickCallsBefore + 1);

    unmount();
  });

  it('defers polling to 10s when document.hidden is true', async () => {
    Object.defineProperty(document, 'hidden', { configurable: true, value: true });

    const { unmount } = renderHook(() => usePolling(5_000, 60_000));
    expect(fetchAllMock).toHaveBeenCalledTimes(1);

    // At 5s quick skips because hidden -> reschedules 10s
    await vi.advanceTimersByTimeAsync(5_000);
    expect(fetchQuickMock).toHaveBeenCalledTimes(0);

    // At 60s full skips because hidden -> reschedules 10s
    await vi.advanceTimersByTimeAsync(55_000);
    expect(fetchAllMock).toHaveBeenCalledTimes(1);

    // Make visible and advance 10s -> both deferred timers now execute
    Object.defineProperty(document, 'hidden', { configurable: true, value: false });
    await vi.advanceTimersByTimeAsync(10_000);
    expect(fetchQuickMock.mock.calls.length).toBeGreaterThanOrEqual(1);
    expect(fetchAllMock).toHaveBeenCalledTimes(2);

    unmount();
  });

  it('prevents overlapping in-flight quick/full fetches and stops rescheduling after unmount', async () => {
    let resolvePendingFull!: () => void;
    let resolvePendingQuick!: () => void;

    fetchAllMock
      .mockResolvedValueOnce(undefined) // initial mount
      .mockImplementationOnce(
        () =>
          new Promise<void>((resolve) => {
            resolvePendingFull = resolve;
          }),
      );
    fetchQuickMock.mockImplementationOnce(
      () =>
        new Promise<void>((resolve) => {
          resolvePendingQuick = resolve;
        }),
    );

    const { rerender, unmount } = renderHook(
      ({ q, f }: { q: number; f: number }) => usePolling(q, f),
      { initialProps: { q: 1_000, f: 2_000 } },
    );

    // Trigger pending quick (at 1s) and pending full (at 2s)
    await vi.advanceTimersByTimeAsync(1_000);
    expect(fetchQuickMock).toHaveBeenCalledTimes(1);
    await vi.advanceTimersByTimeAsync(1_000);
    expect(fetchAllMock).toHaveBeenCalledTimes(2);

    // Changing intervals recreates effects while isFetchingQuick / isFetchingFull refs remain true
    rerender({ q: 500, f: 500 });
    await vi.advanceTimersByTimeAsync(500);
    // Overlap guards block duplicate calls while previous promises are still pending
    expect(fetchQuickMock).toHaveBeenCalledTimes(1);
    expect(fetchAllMock).toHaveBeenCalledTimes(2);

    // Unmount while both promises are still unresolved; resolving afterwards must not schedule new timers
    unmount();
    resolvePendingQuick();
    resolvePendingFull();
    await Promise.resolve();

    await vi.advanceTimersByTimeAsync(60_000);
    expect(fetchQuickMock).toHaveBeenCalledTimes(1);
    expect(fetchAllMock).toHaveBeenCalledTimes(2);
  });

  it('stays completely idle when zeroNodeIdle is true and refetches on NODE_CHANGED_EVENT', async () => {
    nodeRegistry.resetForTests();
    nodeRegistry.setRemoteOnlyMode(true);

    const { unmount } = renderHook(() => usePolling(1_000, 2_000));
    await vi.advanceTimersByTimeAsync(20_000);
    expect(fetchAllMock).not.toHaveBeenCalled();
    expect(fetchQuickMock).not.toHaveBeenCalled();

    // Node change event while still idle does not fetch
    window.dispatchEvent(new CustomEvent(NODE_CHANGED_EVENT, { detail: { nodeId: null } }));
    expect(fetchAllMock).not.toHaveBeenCalled();

    // Exits idle on node addition -> fetches immediately and starts intervals
    await act(async () => {
      nodeRegistry.setRemoteOnlyMode(false);
    });
    expect(fetchAllMock).toHaveBeenCalledTimes(1);

    // Explicit NODE_CHANGED_EVENT when active triggers fetchAll
    act(() => {
      window.dispatchEvent(new CustomEvent(NODE_CHANGED_EVENT, { detail: { nodeId: 'nd_1' } }));
    });
    expect(fetchAllMock).toHaveBeenCalledTimes(2);

    unmount();
    nodeRegistry.resetForTests();
  });
});
