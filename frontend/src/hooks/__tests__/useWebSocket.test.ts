import { afterEach, beforeEach, describe, expect, it, vi } from 'vitest';
import { renderHook } from '@testing-library/react';
import { useWebSocket } from '../useWebSocket';
import { useDashboardStore } from '../../store/dashboardStore';
import { api, clearStoredToken, setStoredToken } from '../../lib/api';

class MockWebSocket {
  static CONNECTING = 0;
  static OPEN = 1;
  static CLOSING = 2;
  static CLOSED = 3;
  static instances: MockWebSocket[] = [];
  static throwOnConstruct = false;

  url: string;
  readyState = MockWebSocket.OPEN;
  onopen: (() => void) | null = null;
  onmessage: ((ev: { data: string }) => void) | null = null;
  onclose: ((ev: { code: number; reason?: string }) => void) | null = null;
  onerror: (() => void) | null = null;
  send = vi.fn();
  close = vi.fn();

  constructor(url: string) {
    if (MockWebSocket.throwOnConstruct) {
      throw new Error('WS blocked');
    }
    this.url = url;
    MockWebSocket.instances.push(this);
  }
}

describe('useWebSocket', () => {
  let setWsConnectedMock: ReturnType<typeof vi.fn>;
  let fetchQuickMock: ReturnType<typeof vi.fn>;
  let fetchAllMock: ReturnType<typeof vi.fn>;
  let updateTickPriceMock: ReturnType<typeof vi.fn>;
  let addActivityMock: ReturnType<typeof vi.fn>;

  beforeEach(() => {
    vi.useFakeTimers();
    MockWebSocket.instances = [];
    MockWebSocket.throwOnConstruct = false;
    vi.stubGlobal('WebSocket', MockWebSocket as unknown as typeof WebSocket);
    clearStoredToken();

    setWsConnectedMock = vi.fn();
    fetchQuickMock = vi.fn().mockResolvedValue(undefined);
    fetchAllMock = vi.fn().mockResolvedValue(undefined);
    updateTickPriceMock = vi.fn();
    addActivityMock = vi.fn();

    useDashboardStore.setState({
      setWsConnected: setWsConnectedMock as unknown as (c: boolean) => void,
      fetchQuick: fetchQuickMock as unknown as () => Promise<void>,
      fetchAll: fetchAllMock as unknown as () => Promise<void>,
      updateTickPrice: updateTickPriceMock as unknown as (t: Record<string, unknown>) => void,
      addActivity: addActivityMock as unknown as (e: Record<string, unknown>) => void,
    });
  });

  afterEach(() => {
    vi.useRealTimers();
    vi.unstubAllGlobals();
    vi.restoreAllMocks();
    clearStoredToken();
  });

  it('connects with ephemeral ticket, sends 25s pings, handles all event types, tracks since_seq, and cleans up', async () => {
    vi.spyOn(api, 'createWsTicket').mockResolvedValue({ ticket: 'ws-tkt-1', role: 'admin' } as never);
    vi.spyOn(Math, 'random').mockReturnValue(0);

    const { unmount } = renderHook(() => useWebSocket());
    await vi.advanceTimersByTimeAsync(0);

    expect(MockWebSocket.instances).toHaveLength(1);
    const ws1 = MockWebSocket.instances[0];
    expect(ws1.url).toContain('/ws/live-feed?ticket=ws-tkt-1');

    ws1.onopen?.();
    expect(setWsConnectedMock).toHaveBeenCalledWith(true);

    // 25s ping sends when OPEN, skips when not OPEN
    vi.advanceTimersByTime(25_000);
    expect(ws1.send).toHaveBeenCalledWith('ping');
    ws1.readyState = MockWebSocket.CLOSED;
    vi.advanceTimersByTime(25_000);
    expect(ws1.send).toHaveBeenCalledTimes(1);
    ws1.readyState = MockWebSocket.OPEN;

    // Ignored frames
    ws1.onmessage?.({ data: 'pong' });
    ws1.onmessage?.({ data: '{invalid-json' });
    ws1.onmessage?.({ data: JSON.stringify({ type: 'connection_established', as_of_seq: 12 }) });

    // Every event switch case
    ws1.onmessage?.({ data: JSON.stringify({ type: 'open_approvals', seq: 13 }) });
    ws1.onmessage?.({ data: JSON.stringify({ type: 'tick', payload: { symbol: 'EURUSD', bid: 1.09 } }) });
    ws1.onmessage?.({ data: JSON.stringify({ type: 'tick' }) });
    ws1.onmessage?.({ data: JSON.stringify({ type: 'cycle_triggered' }) });
    ws1.onmessage?.({ data: JSON.stringify({ type: 'position_closed' }) });
    ws1.onmessage?.({ data: JSON.stringify({ type: 'order_state_change' }) });
    ws1.onmessage?.({ data: JSON.stringify({ type: 'manual_order_submitted' }) });
    ws1.onmessage?.({ data: JSON.stringify({ type: 'risk_override_updated' }) });
    ws1.onmessage?.({ data: JSON.stringify({ type: 'config_updated' }) });
    ws1.onmessage?.({ data: JSON.stringify({ type: 'kill_switch_activated', payload: { desc: 'kill' } }) });
    ws1.onmessage?.({ data: JSON.stringify({ type: 'circuit_breaker' }) });
    ws1.onmessage?.({ data: JSON.stringify({ type: 'risk_breach', payload: { desc: 'dd' } }) });
    ws1.onmessage?.({ data: JSON.stringify({ type: 'approval_requested', payload: { id: 1 } }) });
    ws1.onmessage?.({ data: JSON.stringify({ type: 'approval_resolved' }) });
    ws1.onmessage?.({ data: JSON.stringify({ type: 'trade_approved', payload: { id: 2 } }) });
    ws1.onmessage?.({ data: JSON.stringify({ type: 'steer_injected' }) });
    ws1.onmessage?.({ data: JSON.stringify({ type: 'analysis_cycle_start', payload: { id: 3 } }) });
    ws1.onmessage?.({ data: JSON.stringify({ type: 'analysis_step_start' }) });
    ws1.onmessage?.({ data: JSON.stringify({ type: 'analysis_step_complete', payload: { id: 4 } }) });
    ws1.onmessage?.({ data: JSON.stringify({ type: 'analysis_cycle_complete' }) });

    expect(updateTickPriceMock).toHaveBeenCalledTimes(1);
    expect(updateTickPriceMock).toHaveBeenCalledWith({ symbol: 'EURUSD', bid: 1.09 });
    expect(fetchQuickMock).toHaveBeenCalledTimes(13);
    expect(fetchAllMock).toHaveBeenCalledTimes(5);
    expect(addActivityMock).toHaveBeenCalledTimes(6);

    // Close triggers reconnect with since_seq=13 and clears old socket (even if old close throws)
    ws1.close.mockImplementationOnce(() => {
      throw new Error('already closed');
    });
    ws1.onclose?.({ code: 1006 });
    expect(setWsConnectedMock).toHaveBeenCalledWith(false);

    await vi.advanceTimersByTimeAsync(1500);
    expect(MockWebSocket.instances).toHaveLength(2);
    expect(MockWebSocket.instances[1].url).toContain('since_seq=13&ticket=ws-tkt-1');
    MockWebSocket.instances[1].onopen?.();
    expect(setWsConnectedMock).toHaveBeenLastCalledWith(true);

    unmount();
    expect(MockWebSocket.instances[1].onclose).toBeNull();
    expect(MockWebSocket.instances[1].close).toHaveBeenCalled();
  });

  it('falls back to in-band auth on ticket failure, handles wss:, onerror, constructor throw, and 1008 5-attempt cap', async () => {
    setStoredToken('inband-api-key', 'memory');
    vi.spyOn(api, 'createWsTicket').mockRejectedValue(new Error('ticket endpoint down'));
    vi.spyOn(Math, 'random').mockReturnValue(0);

    const originalLocation = window.location;
    Object.defineProperty(window, 'location', {
      configurable: true,
      value: { ...originalLocation, protocol: 'https:', host: 'monika.local' },
    });

    try {
      const { unmount } = renderHook(() => useWebSocket());
      await vi.advanceTimersByTimeAsync(0);

      const ws1 = MockWebSocket.instances[0];
      expect(ws1.url).toBe('wss://monika.local/ws/live-feed');
      ws1.onopen?.();
      expect(ws1.send).toHaveBeenCalledWith(
        JSON.stringify({ type: 'authenticate', token: 'inband-api-key' }),
      );

      // onerror sets disconnected and closes socket (catching close errors)
      ws1.close.mockImplementationOnce(() => {
        throw new Error('close failed');
      });
      ws1.onerror?.();
      expect(setWsConnectedMock).toHaveBeenCalledWith(false);

      // Simulate 5 policy violation (1008) closes: attempts 1..4 reconnect after 15s, attempt 5 stops
      for (let i = 0; i < 4; i++) {
        const current = MockWebSocket.instances[MockWebSocket.instances.length - 1];
        current.onclose?.({ code: 1008 });
        await vi.advanceTimersByTimeAsync(15_000);
      }
      expect(MockWebSocket.instances).toHaveLength(5);

      // 5th 1008 close hits reconnectAttempts >= 5 cap and does NOT reconnect
      MockWebSocket.instances[4].onclose?.({ code: 1008 });
      await vi.advanceTimersByTimeAsync(60_000);
      expect(MockWebSocket.instances).toHaveLength(5);

      unmount();
    } finally {
      Object.defineProperty(window, 'location', {
        configurable: true,
        value: originalLocation,
      });
    }

    // Constructor throwing triggers catch backoff reconnect
    MockWebSocket.instances = [];
    MockWebSocket.throwOnConstruct = true;
    const { unmount: unmount2 } = renderHook(() => useWebSocket());
    await vi.advanceTimersByTimeAsync(0);
    expect(setWsConnectedMock).toHaveBeenCalledWith(false);

    MockWebSocket.throwOnConstruct = false;
    await vi.advanceTimersByTimeAsync(3000);
    expect(MockWebSocket.instances).toHaveLength(1);
    unmount2();
  });

  it('handles SSR window === undefined without connecting', async () => {
    const originalWindow = globalThis.window;
    // Render first in jsdom, then test connect guard? Cannot renderHook if window is undefined during render,
    // so check no-op when window is temporarily undefined during reconnect callback:
    vi.spyOn(api, 'createWsTicket').mockResolvedValue({ ticket: 't' } as never);
    vi.spyOn(Math, 'random').mockReturnValue(0);
    const { unmount } = renderHook(() => useWebSocket());
    await vi.advanceTimersByTimeAsync(0);

    MockWebSocket.instances[0].onclose?.({ code: 1006 });
    vi.stubGlobal('window', undefined);
    try {
      await vi.advanceTimersByTimeAsync(2000);
      expect(MockWebSocket.instances).toHaveLength(1);
    } finally {
      vi.stubGlobal('window', originalWindow);
      unmount();
    }
  });
});
