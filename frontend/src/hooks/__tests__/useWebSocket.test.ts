import { afterEach, beforeEach, describe, expect, it, vi } from 'vitest';
import { renderHook } from '@testing-library/react';
import { useWebSocket } from '../useWebSocket';
import { useDashboardStore } from '../../store/dashboardStore';
import { api, ApiError, clearStoredToken, setStoredToken } from '../../lib/api';
import { createWebAdapter, resetNativeBridge, setNativeBridge } from '../../lib/nativeBridge';
import { NODE_CHANGED_EVENT, nodeRegistry } from '../../lib/nodeRegistry';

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
    vi.spyOn(api, 'authStatus').mockResolvedValue({
      authenticated: true,
      is_localhost: true,
      auth_required: false,
      auth_mode: 'local_session',
    } as never);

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
    vi.spyOn(api, 'createWsTicket').mockResolvedValue({ ticket: 'ws-tkt-1' } as never);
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
    ws1.onmessage?.({ data: JSON.stringify({ type: 'unknown_noop_event' }) });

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
    const roomEvents: string[] = [];
    const onRoom = (e: Event) => {
      const ce = e as CustomEvent<{ type?: string }>;
      if (ce.detail?.type) roomEvents.push(ce.detail.type);
    };
    window.addEventListener('monika:agent-room-event', onRoom);

    ws1.onmessage?.({ data: JSON.stringify({ type: 'analysis_step_complete', payload: { id: 4 } }) });
    ws1.onmessage?.({ data: JSON.stringify({ type: 'analysis_cycle_complete' }) });
    ws1.onmessage?.({ data: JSON.stringify({ type: 'agent_room_event', payload: { group_id: 'macro' } }) });
    ws1.onmessage?.({ data: JSON.stringify({ type: 'agent_interrupt', payload: { group_id: 'macro', interrupted: true } }) });
    ws1.onmessage?.({ data: JSON.stringify({ type: 'orchestration_update', payload: {} }) });

    window.removeEventListener('monika:agent-room-event', onRoom);
    expect(roomEvents).toEqual(['agent_room_event', 'agent_interrupt', 'orchestration_update']);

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

  it('pauses on 401/403 without opening WS, wakes on setStoredToken, stops 1008 cap even with onopen, and guards races', async () => {
    vi.spyOn(Math, 'random').mockReturnValue(0);

    // 1. 401/403 from createWsTicket with empty token does NOT open WebSocket or retry loop
    const ticketSpy = vi
      .spyOn(api, 'createWsTicket')
      .mockRejectedValueOnce(new ApiError('Unauthorized', 401))
      .mockResolvedValueOnce({ ticket: 'after-login-tkt' } as never);

    const { unmount } = renderHook(() => useWebSocket());
    await vi.advanceTimersByTimeAsync(0);
    expect(MockWebSocket.instances).toHaveLength(0);
    expect(setWsConnectedMock).toHaveBeenCalledWith(false);

    // Even after 60s, no retry timer fires while paused waiting for auth
    await vi.advanceTimersByTimeAsync(60_000);
    expect(ticketSpy).toHaveBeenCalledTimes(1);
    expect(MockWebSocket.instances).toHaveLength(0);

    // Submitting token wakes useWebSocket immediately via AUTH_TOKEN_CHANGED_EVENT
    setStoredToken('fresh-admin-key', 'memory');
    await vi.advanceTimersByTimeAsync(0);
    expect(ticketSpy).toHaveBeenCalledTimes(2);
    expect(MockWebSocket.instances).toHaveLength(1);
    const authedWs = MockWebSocket.instances[0];
    expect(authedWs.url).toContain('/ws/live-feed?ticket=after-login-tkt');
    authedWs.onopen?.();
    expect(setWsConnectedMock).toHaveBeenLastCalledWith(true);

    // Clearing token closes active socket cleanly without scheduling reconnect
    clearStoredToken();
    expect(authedWs.close).toHaveBeenCalled();
    await vi.advanceTimersByTimeAsync(30_000);
    expect(MockWebSocket.instances).toHaveLength(1);
    unmount();

    // 2. Non-auth failure or empty ticket response with empty token backs off without opening WS
    MockWebSocket.instances = [];
    ticketSpy
      .mockResolvedValueOnce({ ticket: '' } as never)
      .mockRejectedValueOnce(new Error('network blip'))
      .mockResolvedValueOnce({ ticket: 'recovered-tkt' } as never);
    const { unmount: unmountRetry } = renderHook(() => useWebSocket());
    await vi.advanceTimersByTimeAsync(0);
    expect(MockWebSocket.instances).toHaveLength(0);
    await vi.advanceTimersByTimeAsync(1500);
    expect(MockWebSocket.instances).toHaveLength(0);
    await vi.advanceTimersByTimeAsync(2250);
    expect(MockWebSocket.instances).toHaveLength(1);
    expect(MockWebSocket.instances[0].url).toContain('?ticket=recovered-tkt');
    unmountRetry();

    // 3. In-band onopen MUST NOT set wsConnected or reset 1008 retry cap until authenticated frame arrives
    MockWebSocket.instances = [];
    setWsConnectedMock.mockClear();
    setStoredToken('inband-wrong-key', 'memory');
    ticketSpy.mockRejectedValue(new Error('ticket endpoint down'));

    const { unmount: unmountCap } = renderHook(() => useWebSocket());
    await vi.advanceTimersByTimeAsync(0);
    for (let i = 0; i < 4; i++) {
      const sock = MockWebSocket.instances[MockWebSocket.instances.length - 1];
      sock.onopen?.();
      expect(setWsConnectedMock).not.toHaveBeenCalledWith(true);
      sock.onclose?.({ code: 1008 });
      await vi.advanceTimersByTimeAsync(15_000);
    }
    expect(MockWebSocket.instances).toHaveLength(5);
    const fifth = MockWebSocket.instances[4];
    fifth.onopen?.();
    fifth.onclose?.({ code: 1008 });
    await vi.advanceTimersByTimeAsync(60_000);
    expect(MockWebSocket.instances).toHaveLength(5);

    // Receiving first authenticated server frame marks wsConnected=true (and non-OPEN onopen skips send)
    clearStoredToken();
    setStoredToken('good-inband', 'memory');
    await vi.advanceTimersByTimeAsync(0);
    const sixth = MockWebSocket.instances[5];
    sixth.readyState = MockWebSocket.CLOSED;
    sixth.onopen?.();
    expect(sixth.send).not.toHaveBeenCalledWith(expect.stringContaining('authenticate'));
    sixth.readyState = MockWebSocket.OPEN;
    sixth.onmessage?.({ data: JSON.stringify({ type: 'tick', payload: { symbol: 'XAUUSD', bid: 2650 } }) });
    expect(setWsConnectedMock).toHaveBeenCalledWith(true);
    unmountCap();

    // 4. Unmount during pending createWsTicket + superseded connectGen + late socket callbacks
    MockWebSocket.instances = [];
    let resolvePendingTicket!: (v: { ticket: string }) => void;
    ticketSpy.mockImplementationOnce(
      () =>
        new Promise((resolve) => {
          resolvePendingTicket = resolve as (v: { ticket: string }) => void;
        }),
    );
    const { unmount: unmountPending } = renderHook(() => useWebSocket());
    unmountPending();
    resolvePendingTicket({ ticket: 'stale-unmount-tkt' });
    await Promise.resolve();
    expect(MockWebSocket.instances).toHaveLength(0);

    // Superseded in-flight createWsTicket (connectGen mismatch) ignores stale ticket
    let resolveSuperseded!: (v: { ticket: string }) => void;
    ticketSpy
      .mockImplementationOnce(
        () =>
          new Promise((resolve) => {
            resolveSuperseded = resolve as (v: { ticket: string }) => void;
          }),
      )
      .mockResolvedValueOnce({ ticket: 'newer-tkt' } as never);
    const { unmount: unmountSuperseded } = renderHook(() => useWebSocket());
    setStoredToken('superseding-token', 'memory');
    await vi.advanceTimersByTimeAsync(0);
    expect(MockWebSocket.instances).toHaveLength(1);
    expect(MockWebSocket.instances[0].url).toContain('?ticket=newer-tkt');
    resolveSuperseded({ ticket: 'stale-superseded-tkt' });
    await Promise.resolve();
    expect(MockWebSocket.instances).toHaveLength(1);
    unmountSuperseded();

    // Late socket callbacks after unmount are ignored cleanly
    MockWebSocket.instances = [];
    ticketSpy.mockResolvedValue({ ticket: 'late-cb-tkt' } as never);
    const { unmount: unmountLate } = renderHook(() => useWebSocket());
    await vi.advanceTimersByTimeAsync(0);
    const lateSock = MockWebSocket.instances[0];
    const savedOnOpen = lateSock.onopen;
    const savedOnMsg = lateSock.onmessage;
    const savedOnErr = lateSock.onerror;
    const savedOnClose = lateSock.onclose;
    unmountLate();
    savedOnOpen?.();
    savedOnMsg?.({ data: JSON.stringify({ type: 'tick' }) });
    savedOnErr?.();
    savedOnClose?.({ code: 1006 });
  });

  it('wsAuth covers localhost auto-bootstrap, auth_required pause, and authStatus 401 pause', async () => {
    const authStatusSpy = vi.spyOn(api, 'authStatus');
    const ticketSpy = vi.spyOn(api, 'createWsTicket').mockResolvedValue({ ticket: 'boot-tkt' } as never);
    const fetchMock = vi.fn().mockResolvedValue({ ok: true });
    vi.stubGlobal('fetch', fetchMock);

    // 1. Localhost auto-bootstrap succeeds -> opens WS with ticket
    authStatusSpy.mockResolvedValueOnce({
      authenticated: false,
      is_localhost: true,
      auth_required: false,
      auth_mode: 'none',
    } as never);
    const { unmount: unmount1 } = renderHook(() => useWebSocket());
    await vi.advanceTimersByTimeAsync(0);
    expect(fetchMock).toHaveBeenCalledWith('/api/v1/auth/local-session', {
      method: 'POST',
      credentials: 'same-origin',
    });
    expect(MockWebSocket.instances).toHaveLength(1);
    unmount1();

    // 2. Localhost bootstrap fails (!res.ok) -> retry_backoff without opening WS
    MockWebSocket.instances = [];
    fetchMock.mockResolvedValueOnce({ ok: false });
    authStatusSpy.mockResolvedValueOnce({
      authenticated: false,
      is_localhost: true,
      auth_required: false,
      auth_mode: 'none',
    } as never);
    const { unmount: unmount2 } = renderHook(() => useWebSocket());
    await vi.advanceTimersByTimeAsync(0);
    expect(MockWebSocket.instances).toHaveLength(0);
    expect(ticketSpy).toHaveBeenCalledTimes(1);
    unmount2();

    // 3. auth_required=true and unauthenticated -> pause_auth immediately
    authStatusSpy.mockResolvedValueOnce({
      authenticated: false,
      is_localhost: false,
      auth_required: true,
      auth_mode: 'none',
    } as never);
    const { unmount: unmount3 } = renderHook(() => useWebSocket());
    await vi.advanceTimersByTimeAsync(0);
    expect(MockWebSocket.instances).toHaveLength(0);
    expect(ticketSpy).toHaveBeenCalledTimes(1);
    unmount3();

    // 4. authStatus throws 401 ApiError -> pause_auth immediately
    authStatusSpy.mockRejectedValueOnce(new ApiError('Unauthorized', 401));
    const { unmount: unmount4 } = renderHook(() => useWebSocket());
    await vi.advanceTimersByTimeAsync(0);
    expect(MockWebSocket.instances).toHaveLength(0);
    expect(ticketSpy).toHaveBeenCalledTimes(1);
    unmount4();
  });

  it('stays idle when zeroNodeIdle is active and reconnects to new node URL on NODE_CHANGED_EVENT', async () => {
    nodeRegistry.resetForTests();
    nodeRegistry.setRemoteOnlyMode(true);
    const ticketSpy = vi.spyOn(api, 'createWsTicket').mockResolvedValue({ ticket: 'node-tkt-1' } as never);
    setStoredToken('mkd_node_tok', 'memory');

    const { unmount } = renderHook(() => useWebSocket());
    await vi.advanceTimersByTimeAsync(0);
    expect(MockWebSocket.instances).toHaveLength(0);
    expect(setWsConnectedMock).toHaveBeenCalledWith(false);

    // Emit NODE_CHANGED_EVENT while still idle -> stays disconnected
    window.dispatchEvent(new CustomEvent(NODE_CHANGED_EVENT, { detail: { nodeId: null } }));
    await vi.advanceTimersByTimeAsync(0);
    expect(MockWebSocket.instances).toHaveLength(0);

    // Register node & switch -> connects to new node WS endpoint
    nodeRegistry.setRemoteOnlyMode(false);
    await nodeRegistry.upsertNode(
      {
        nodeId: 'nd_vps_ws',
        label: 'VPS',
        mode: 'vps',
        endpoints: ['https://vps-ws.ts.net'],
        authKind: 'device_token',
      },
      'mkd_node_tok',
    );
    await nodeRegistry.switchActiveNode('nd_vps_ws');
    await vi.advanceTimersByTimeAsync(0);
    expect(ticketSpy).toHaveBeenCalled();
    expect(MockWebSocket.instances.length).toBeGreaterThanOrEqual(1);
    const activeWs = MockWebSocket.instances[MockWebSocket.instances.length - 1];
    expect(activeWs.url).toContain('wss://vps-ws.ts.net/ws/live-feed');
    activeWs.onopen?.();

    // Switching again clears active pingTimer cleanly
    window.dispatchEvent(new CustomEvent(NODE_CHANGED_EVENT, { detail: { nodeId: 'nd_vps_ws' } }));
    await vi.advanceTimersByTimeAsync(0);

    unmount();
    nodeRegistry.resetForTests();
  });

  it('dispatches Android local notifications on critical/HITL events and runs failover probe on non-1008 disconnect', async () => {
    nodeRegistry.resetForTests();
    const notifyMock = vi.fn().mockResolvedValue(undefined);
    setNativeBridge({
      ...createWebAdapter(),
      getPlatform: () => 'tauri-android',
      sendLocalNotification: notifyMock,
    });

    vi.spyOn(api, 'createWsTicket').mockResolvedValue({ ticket: 'android-tkt' } as never);
    vi.spyOn(Math, 'random').mockReturnValue(0);
    const failoverSpy = vi.spyOn(nodeRegistry, 'probeAndFailoverActiveNode').mockResolvedValue('https://vps2.ts.net');

    await nodeRegistry.upsertNode(
      {
        nodeId: 'nd_android_ws',
        label: 'Android VPS',
        mode: 'vps',
        endpoints: ['https://192.168.1.50:8443', 'https://vps2.ts.net'],
        authKind: 'device_token',
      },
      'mkd_android_tok',
    );
    await nodeRegistry.switchActiveNode('nd_android_ws');

    const { unmount } = renderHook(() => useWebSocket());
    await vi.advanceTimersByTimeAsync(0);

    const ws1 = MockWebSocket.instances[0];
    ws1.onopen?.();
    ws1.onmessage?.({ data: JSON.stringify({ type: 'kill_switch_activated', payload: { id: 1 } }) });
    ws1.onmessage?.({ data: JSON.stringify({ type: 'approval_requested', payload: { id: 2 } }) });

    expect(notifyMock).toHaveBeenCalledWith({
      channelId: 'monika_critical_alerts',
      title: 'Monika Critical Risk Alert',
      body: 'Event: kill switch activated',
    });
    expect(notifyMock).toHaveBeenCalledWith({
      channelId: 'monika_hitl_approvals',
      title: 'Monika Trade Approval Pending',
      body: 'Open Positions tab to review and confirm with biometrics.',
    });

    // Abnormal disconnect (1006) triggers failover probe before reconnect
    ws1.onclose?.({ code: 1006 });
    await vi.advanceTimersByTimeAsync(2000);
    expect(failoverSpy).toHaveBeenCalledTimes(1);

    // Revoke close (1008) does NOT trigger failover probe
    const ws2 = MockWebSocket.instances[1];
    ws2.onclose?.({ code: 1008 });
    await vi.advanceTimersByTimeAsync(16_000);
    expect(failoverSpy).toHaveBeenCalledTimes(1);

    // Unmounting while failover probe is in-flight prevents stale reconnect
    let resolveDelayed!: (v: string | null) => void;
    failoverSpy.mockImplementationOnce(
      () =>
        new Promise((resolve) => {
          resolveDelayed = resolve;
        }),
    );
    const ws3 = MockWebSocket.instances[2];
    ws3.onclose?.({ code: 1006 });
    await vi.advanceTimersByTimeAsync(3500);
    unmount();
    resolveDelayed(null);
    await vi.advanceTimersByTimeAsync(0);
    expect(MockWebSocket.instances).toHaveLength(3);

    failoverSpy.mockRestore();
    resetNativeBridge();
    nodeRegistry.resetForTests();
  });
});
