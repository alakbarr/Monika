import { afterEach, beforeEach, describe, expect, it, vi } from 'vitest';
import { act, renderHook } from '@testing-library/react';
import { RESUME_CHAT_SESSION_EVENT, requestResumeChatSession, useAgentChatWs } from '../useAgentChatWs';
import { api, ApiError, clearStoredToken, setStoredToken } from '../../lib/api';
import { NODE_CHANGED_EVENT, nodeRegistry } from '../../lib/nodeRegistry';

class MockChatWebSocket {
  static CONNECTING = 0;
  static OPEN = 1;
  static CLOSED = 3;
  static instances: MockChatWebSocket[] = [];

  url: string;
  readyState = MockChatWebSocket.OPEN;
  onopen: (() => void) | null = null;
  onmessage: ((ev: { data: string }) => void) | null = null;
  onclose: ((ev: { code: number; reason?: string }) => void) | null = null;
  onerror: ((err: unknown) => void) | null = null;
  send = vi.fn();
  close = vi.fn();

  constructor(url: string) {
    this.url = url;
    MockChatWebSocket.instances.push(this);
  }
}

describe('useAgentChatWs', () => {
  beforeEach(() => {
    vi.useFakeTimers();
    MockChatWebSocket.instances = [];
    window.sessionStorage.clear();
    vi.stubGlobal('WebSocket', MockChatWebSocket as unknown as typeof WebSocket);
    clearStoredToken();
  });

  afterEach(() => {
    vi.useRealTimers();
    vi.unstubAllGlobals();
    vi.restoreAllMocks();
    window.sessionStorage.clear();
    clearStoredToken();
  });

  it('connects with ticket, handles streaming, tools, media/downloads, approvals, and user actions', async () => {
    vi.spyOn(api, 'createWsTicket').mockResolvedValue({ ticket: 'chat-tkt-1', role: 'admin' } as never);
    vi.spyOn(Math, 'random').mockReturnValue(0);
    const consoleErrSpy = vi.spyOn(console, 'error').mockImplementation(() => {});
    const consoleWarnSpy = vi.spyOn(console, 'warn').mockImplementation(() => {});

    const { result, unmount } = renderHook(() => useAgentChatWs());
    await act(async () => {
      await vi.advanceTimersByTimeAsync(0);
    });

    expect(MockChatWebSocket.instances).toHaveLength(1);
    const ws = MockChatWebSocket.instances[0];
    expect(ws.url).toContain('/ws/agent-chat?ticket=chat-tkt-1');

    act(() => {
      ws.onopen?.();
    });
    expect(result.current.wsConnected).toBe(true);

    // 25s ping (OPEN vs CLOSED)
    act(() => {
      vi.advanceTimersByTime(25_000);
    });
    expect(ws.send).toHaveBeenCalledWith('ping');
    ws.readyState = MockChatWebSocket.CLOSED;
    act(() => {
      vi.advanceTimersByTime(25_000);
    });
    expect(ws.send).toHaveBeenCalledTimes(1);
    ws.readyState = MockChatWebSocket.OPEN;

    // connection_established (with & without tier_models), history (empty & non-empty), pong, malformed
    act(() => {
      ws.onmessage?.({ data: 'pong' });
      ws.onmessage?.({ data: '{bad json' });
      ws.onmessage?.({ data: JSON.stringify({ type: 'connection_established', seq: 1 }) });
      ws.onmessage?.({
        data: JSON.stringify({
          type: 'connection_established',
          seq: 2,
          tier_models: { fast: 'gemini-flash' },
        }),
      });
      ws.onmessage?.({ data: JSON.stringify({ type: 'history', messages: [] }) });
      ws.onmessage?.({
        data: JSON.stringify({
          type: 'history',
          seq: 3,
          messages: [{ id: 'h1', role: 'user', text: 'Previous question', timestamp: '2025-01-01T00:00:00Z' }],
        }),
      });
    });
    expect(consoleErrSpy).toHaveBeenCalled();
    expect(result.current.tierModels).toEqual({ fast: 'gemini-flash' });
    expect(result.current.messages).toHaveLength(1);

    // sendMessage ignores blank, sends valid message
    act(() => {
      result.current.sendMessage('   ');
      result.current.sendMessage('  analyze XAUUSD  ', 'pro');
    });
    expect(result.current.isProcessing).toBe(true);
    expect(ws.send).toHaveBeenCalledWith(
      JSON.stringify({ type: 'message', text: 'analyze XAUUSD', model: 'pro' }),
    );

    // tool_start and tool_result
    act(() => {
      ws.onmessage?.({
        data: JSON.stringify({ type: 'tool_start', tool: 'get_price', input: { symbol: 'XAUUSD' } }),
      });
      ws.onmessage?.({
        data: JSON.stringify({ type: 'tool_start', tool: 'other_tool', input: {} }),
      });
      ws.onmessage?.({
        data: JSON.stringify({ type: 'tool_result', tool: 'get_price', summary: '2650.00' }),
      });
    });
    expect(result.current.activeToolEvents.map((e) => e.tool)).toEqual(['other_tool', 'get_price']);

    // thought_delta (creates streaming message -> appends) + delta (appends) + complete (finalizes)
    act(() => {
      ws.onmessage?.({ data: JSON.stringify({ type: 'thought_delta', text: 'Checking trend...' }) });
      ws.onmessage?.({ data: JSON.stringify({ type: 'thought_delta', text: ' done.' }) });
      ws.onmessage?.({ data: JSON.stringify({ type: 'delta', text: 'Gold is bullish' }) });
      ws.onmessage?.({ data: JSON.stringify({ type: 'delta', text: ' above 2640.' }) });
      ws.onmessage?.({
        data: JSON.stringify({ type: 'complete', text: '', tools_used: ['get_price'] }),
      });
    });
    let lastMsg = result.current.messages[result.current.messages.length - 1];
    expect(lastMsg.thought).toBe('Checking trend... done.');
    expect(lastMsg.text).toBe('Gold is bullish above 2640.');
    expect(lastMsg.isStreaming).toBe(false);
    expect(lastMsg.toolsUsed).toEqual(['get_price']);
    expect(result.current.isProcessing).toBe(false);

    // delta creates new streaming msg -> thought_delta without prior thought -> complete overwrites text
    act(() => {
      ws.onmessage?.({ data: JSON.stringify({ type: 'delta', text: 'Draft' }) });
      ws.onmessage?.({ data: JSON.stringify({ type: 'thought_delta', text: 'Late thought' }) });
      ws.onmessage?.({ data: JSON.stringify({ type: 'complete', text: 'Final answer' }) });
    });
    lastMsg = result.current.messages[result.current.messages.length - 1];
    expect(lastMsg.text).toBe('Final answer');
    expect(lastMsg.thought).toBe('Late thought');

    // complete without prior streaming message
    act(() => {
      ws.onmessage?.({ data: JSON.stringify({ type: 'complete', text: 'Direct complete' }) });
    });
    expect(result.current.messages[result.current.messages.length - 1].text).toBe('Direct complete');

    // chart_image (data:, raw base64, empty)
    act(() => {
      ws.onmessage?.({
        data: JSON.stringify({ type: 'chart_image', data: 'data:image/jpeg;base64,AAA', caption: 'Chart 1' }),
      });
      ws.onmessage?.({ data: JSON.stringify({ type: 'chart_image', image_data: 'BBB' }) });
      ws.onmessage?.({ data: JSON.stringify({ type: 'chart_image' }) });
    });
    const imgMsgs = result.current.messages.slice(-3);
    expect(imgMsgs[0].chart_image).toBe('data:image/jpeg;base64,AAA');
    expect(imgMsgs[0].text).toBe('Chart 1');
    expect(imgMsgs[1].chart_image).toBe('data:image/png;base64,BBB');
    expect(imgMsgs[2].chart_image).toBeUndefined();

    // file_download: base64, valid https URL, loopback http URL, rejected non-loopback http / javascript / malformed URLs
    act(() => {
      ws.onmessage?.({
        data: JSON.stringify({ type: 'file_download', data: 'QUJD', filename: 'tear sheet!.pdf', text: 'Ready' }),
      });
      ws.onmessage?.({
        data: JSON.stringify({ type: 'file_download', url: 'https://cdn.example.com/rep.csv' }),
      });
      ws.onmessage?.({
        data: JSON.stringify({ type: 'file_download', url: 'http://127.0.0.1:8000/api/v1/reports/local.pdf' }),
      });
      ws.onmessage?.({
        data: JSON.stringify({ type: 'file_download', url: 'http://evil.example.com/steal.pdf' }),
      });
      ws.onmessage?.({
        data: JSON.stringify({ type: 'file_download', download_url: 'javascript:alert(1)' }),
      });
      ws.onmessage?.({
        data: JSON.stringify({ type: 'file_download', url: 'http://[invalid' }),
      });
    });
    const dlMsgs = result.current.messages.slice(-6);
    expect(dlMsgs[0].file_download).toEqual({
      url: 'data:application/octet-stream;base64,QUJD',
      filename: 'tear_sheet_.pdf',
    });
    expect(dlMsgs[1].file_download).toEqual({
      url: 'https://cdn.example.com/rep.csv',
      filename: 'report.pdf',
    });
    expect(dlMsgs[2].file_download).toEqual({
      url: 'http://127.0.0.1:8000/api/v1/reports/local.pdf',
      filename: 'report.pdf',
    });
    expect(dlMsgs[3].file_download?.url).toBe('#');
    expect(dlMsgs[4].file_download?.url).toBe('#');
    expect(dlMsgs[5].file_download?.url).toBe('#');

    // approval_request & respondApproval
    act(() => {
      ws.onmessage?.({
        data: JSON.stringify({
          type: 'approval_request',
          action: { action_id: 'act-1', description: 'BUY 0.1 XAUUSD' },
        }),
      });
      ws.onmessage?.({
        data: JSON.stringify({
          type: 'approval_request',
          action: { action_id: 'act-2' },
        }),
      });
    });
    act(() => {
      result.current.respondApproval('act-1', 'allow_once');
    });
    expect(ws.send).toHaveBeenCalledWith(
      JSON.stringify({ type: 'approval_response', action_id: 'act-1', decision: 'allow_once' }),
    );
    const act1Msg = result.current.messages.find((m) => m.text.includes('BUY 0.1 XAUUSD'));
    expect(act1Msg?.pendingAction).toBeUndefined();
    expect(act1Msg?.text).toContain('[Decision: ALLOW_ONCE]');

    // interrupt, interrupted, error (with & without message), session_reset
    act(() => {
      result.current.interrupt();
      ws.onmessage?.({ data: JSON.stringify({ type: 'interrupted' }) });
      ws.onmessage?.({ data: JSON.stringify({ type: 'error', message: 'LLM timeout' }) });
      ws.onmessage?.({ data: JSON.stringify({ type: 'error' }) });
    });
    expect(ws.send).toHaveBeenCalledWith(JSON.stringify({ type: 'interrupt' }));
    expect(result.current.messages.slice(-2).map((m) => m.text)).toEqual([
      '❌ LLM timeout',
      '❌ An error occurred during chat turn.',
    ]);

    act(() => {
      ws.onmessage?.({ data: JSON.stringify({ type: 'session_reset' }) });
    });
    expect(result.current.messages).toEqual([]);

    // Reconnect replaces existing socket (and catches close error) and sends since_seq=3
    ws.close.mockImplementationOnce(() => {
      throw new Error('close error');
    });
    act(() => {
      ws.onerror?.(new Error('socket glitch'));
      ws.onclose?.({ code: 1006 });
    });
    expect(consoleWarnSpy).toHaveBeenCalled();

    await act(async () => {
      await vi.advanceTimersByTimeAsync(2000);
    });
    expect(MockChatWebSocket.instances).toHaveLength(2);
    expect(MockChatWebSocket.instances[1].url).toContain('since_seq=3&ticket=chat-tkt-1');
    act(() => {
      MockChatWebSocket.instances[1].onopen?.();
    });
    expect(result.current.wsConnected).toBe(true);

    // Closed socket guards for sendMessage/interrupt/respondApproval
    MockChatWebSocket.instances[1].readyState = MockChatWebSocket.CLOSED;
    act(() => {
      result.current.sendMessage('ignored');
      result.current.interrupt();
      result.current.respondApproval('act-2', 'deny');
    });

    unmount();
    expect(MockChatWebSocket.instances[1].onclose).toBeNull();
  });

  it('handles in-band fallback, 1008 5-attempt cap, unmount during ticket/onopen/onclose, and ID generator fallbacks', async () => {
    setStoredToken('chat-inband-key', 'memory');
    vi.spyOn(api, 'createWsTicket').mockRejectedValue(new Error('no ticket'));
    vi.spyOn(Math, 'random').mockReturnValue(0);

    const originalLocation = window.location;
    Object.defineProperty(window, 'location', {
      configurable: true,
      value: { ...originalLocation, protocol: 'https:', host: 'chat.local' },
    });

    // Test crypto.getRandomValues fallback + undefined crypto fallback
    const originalCrypto = globalThis.crypto;
    try {
      vi.stubGlobal('crypto', { getRandomValues: (arr: Uint8Array) => arr.fill(0xab) });
      const { result: r1, unmount: u1 } = renderHook(() => useAgentChatWs());
      await act(async () => {
        await vi.advanceTimersByTimeAsync(0);
      });

      const ws1 = MockChatWebSocket.instances[0];
      expect(ws1.url).toBe('wss://chat.local/ws/agent-chat');
      act(() => {
        ws1.onopen?.();
        ws1.onmessage?.({ data: JSON.stringify({ type: 'delta', text: 'Using getRandomValues' }) });
      });
      expect(ws1.send).toHaveBeenCalledWith(
        JSON.stringify({ type: 'authenticate', token: 'chat-inband-key' }),
      );
      expect(r1.current.messages[r1.current.messages.length - 1].id).toContain('msg-');

      // Fallback counter when crypto is undefined
      vi.stubGlobal('crypto', undefined);
      act(() => {
        ws1.onmessage?.({ data: JSON.stringify({ type: 'interrupted' }) });
      });
      expect(r1.current.messages[r1.current.messages.length - 1].id).toMatch(/^msg-\d+-1$/);

      // 5 attempts of 1008 close stop reconnecting
      for (let i = 0; i < 4; i++) {
        const cur = MockChatWebSocket.instances[MockChatWebSocket.instances.length - 1];
        act(() => {
          cur.onclose?.({ code: 1008 });
        });
        await act(async () => {
          await vi.advanceTimersByTimeAsync(15_000);
        });
      }
      const beforeFifth = MockChatWebSocket.instances.length;
      act(() => {
        MockChatWebSocket.instances[beforeFifth - 1].onclose?.({ code: 1008 });
      });
      await act(async () => {
        await vi.advanceTimersByTimeAsync(30_000);
      });
      expect(MockChatWebSocket.instances).toHaveLength(beforeFifth);

      // Late callbacks after unmount are ignored cleanly
      const lastWs = MockChatWebSocket.instances[beforeFifth - 1];
      const savedOnOpen = lastWs.onopen;
      const savedOnMessage = lastWs.onmessage;
      const savedOnClose = lastWs.onclose;
      u1();
      savedOnOpen?.();
      expect(lastWs.close).toHaveBeenCalled();
      savedOnMessage?.({ data: JSON.stringify({ type: 'delta', text: 'ignored' }) });
      savedOnClose?.({ code: 1006 });

      // Unmount while createWsTicket is pending aborts connection creation
      let resolveTicket!: (v: { ticket: string }) => void;
      vi.spyOn(api, 'createWsTicket').mockImplementationOnce(
        () =>
          new Promise((resolve) => {
            resolveTicket = resolve as (v: { ticket: string }) => void;
          }),
      );
      const countBeforeUnmount = MockChatWebSocket.instances.length;
      const { unmount: u2 } = renderHook(() => useAgentChatWs());
      u2();
      await act(async () => {
        resolveTicket({ ticket: 'late-ticket' });
        await Promise.resolve();
      });
      expect(MockChatWebSocket.instances).toHaveLength(countBeforeUnmount);
    } finally {
      vi.stubGlobal('crypto', originalCrypto);
      Object.defineProperty(window, 'location', {
        configurable: true,
        value: originalLocation,
      });
    }
  });

  it('persists session_id across reconnects, hydrates reload history, clears on 1008, and starts new session', async () => {
    vi.spyOn(api, 'createWsTicket').mockResolvedValue({ ticket: 'chat-tkt-sess', role: 'admin' } as never);
    const sessionMsgsSpy = vi
      .spyOn(api, 'sessionMessages')
      .mockResolvedValueOnce([
        { id: 1, session_id: 'dash:admin:1122aabb', role: 'user', message: 'cek XAUUSD', timestamp: '2026-12-03T10:00:00Z' },
        { id: 2, session_id: 'dash:admin:1122aabb', role: 'assistant', message: 'XAUUSD bullish', timestamp: null },
      ] as never);

    // Storage failure fallback on initial read/write
    const getSpy = vi.spyOn(Storage.prototype, 'getItem').mockImplementationOnce(() => {
      throw new Error('blocked');
    });
    const { result, unmount } = renderHook(() => useAgentChatWs());
    getSpy.mockRestore();
    await act(async () => {
      await vi.advanceTimersByTimeAsync(0);
    });
    const ws0 = MockChatWebSocket.instances[0];
    expect(ws0.url).not.toContain('session_id=');

    const setSpy = vi.spyOn(Storage.prototype, 'setItem').mockImplementationOnce(() => {
      throw new Error('quota');
    });
    act(() => {
      ws0.onopen?.();
      ws0.onmessage?.({ data: JSON.stringify({ type: 'connection_established', session_id: '   ' }) });
      ws0.onmessage?.({ data: JSON.stringify({ type: 'connection_established', session_id: 'dash:admin:1122aabb' }) });
    });
    setSpy.mockRestore();
    expect(result.current.sessionId).toBe('dash:admin:1122aabb');
    expect(sessionMsgsSpy).not.toHaveBeenCalled();

    // Reconnect keeps same session_id in query string
    act(() => {
      ws0.onclose?.({ code: 1006 });
    });
    await act(async () => {
      await vi.advanceTimersByTimeAsync(3000);
    });
    expect(MockChatWebSocket.instances[1].url).toContain('session_id=dash%3Aadmin%3A1122aabb');
    unmount();

    // Fresh mount with persisted session_id hydrates history from REST
    window.sessionStorage.setItem('monika.agentChat.sessionId', 'dash:admin:1122aabb');
    const { result: reloaded, unmount: unmountReloaded } = renderHook(() => useAgentChatWs());
    await act(async () => {
      await vi.advanceTimersByTimeAsync(0);
    });
    const wsReload = MockChatWebSocket.instances[2];
    expect(wsReload.url).toContain('session_id=dash%3Aadmin%3A1122aabb');
    await act(async () => {
      wsReload.onopen?.();
      wsReload.onmessage?.({
        data: JSON.stringify({ type: 'connection_established', session_id: 'dash:admin:1122aabb' }),
      });
      await Promise.resolve();
    });
    expect(sessionMsgsSpy).toHaveBeenCalledWith('dash:admin:1122aabb', 50);
    expect(reloaded.current.messages.map((m) => m.text)).toEqual(['cek XAUUSD', 'XAUUSD bullish']);

    // startNewSession clears sessionStorage and connects without ?session_id=
    act(() => {
      reloaded.current.startNewSession();
    });
    await act(async () => {
      await vi.advanceTimersByTimeAsync(0);
    });
    expect(reloaded.current.sessionId).toBeNull();
    expect(window.sessionStorage.getItem('monika.agentChat.sessionId')).toBeNull();
    const wsNew = MockChatWebSocket.instances[3];
    expect(wsNew.url).not.toContain('session_id=');
    expect(reloaded.current.messages).toEqual([]);

    // Hydrate guard when user already dispatched a message before sessionMessages resolves + empty + rejected + unmounted
    unmountReloaded();
    window.sessionStorage.setItem('monika.agentChat.sessionId', 'dash:admin:guard');
    let resolveLate!: (rows: unknown[]) => void;
    sessionMsgsSpy.mockImplementationOnce(
      () =>
        new Promise((res) => {
          resolveLate = res;
        }) as never,
    );
    const { result: guarded, unmount: unmountGuarded } = renderHook(() => useAgentChatWs());
    await act(async () => {
      await vi.advanceTimersByTimeAsync(0);
    });
    const wsGuard = MockChatWebSocket.instances[4];
    act(() => {
      wsGuard.onopen?.();
      wsGuard.onmessage?.({
        data: JSON.stringify({ type: 'connection_established', session_id: 'dash:admin:guard' }),
      });
      guarded.current.sendMessage('msg before hydrate');
    });
    await act(async () => {
      resolveLate([{ id: 9, session_id: 'dash:admin:guard', role: 'user', message: 'old', timestamp: '2026-01-01' }]);
      await Promise.resolve();
    });
    expect(guarded.current.messages.some((m) => m.text === 'msg before hydrate')).toBe(true);
    expect(guarded.current.messages.some((m) => m.text === 'old')).toBe(false);

    // 1008 clears stored session_id
    act(() => {
      wsGuard.onclose?.({ code: 1008 });
    });
    expect(guarded.current.sessionId).toBeNull();
    expect(window.sessionStorage.getItem('monika.agentChat.sessionId')).toBeNull();
    unmountGuarded();

    // Empty rows + rejected sessionMessages + unmount before resolve
    window.sessionStorage.setItem('monika.agentChat.sessionId', 'dash:admin:err');
    sessionMsgsSpy.mockResolvedValueOnce([] as never);
    const { unmount: uEmpty } = renderHook(() => useAgentChatWs());
    await act(async () => {
      await vi.advanceTimersByTimeAsync(0);
    });
    const wsEmpty = MockChatWebSocket.instances[5];
    await act(async () => {
      wsEmpty.onopen?.();
      wsEmpty.onmessage?.({ data: JSON.stringify({ type: 'connection_established', session_id: 'dash:admin:err' }) });
      await Promise.resolve();
    });
    uEmpty();

    window.sessionStorage.setItem('monika.agentChat.sessionId', 'dash:admin:rej');
    sessionMsgsSpy.mockRejectedValueOnce(new Error('network'));
    const { unmount: uRej } = renderHook(() => useAgentChatWs());
    await act(async () => {
      await vi.advanceTimersByTimeAsync(0);
    });
    const wsRej = MockChatWebSocket.instances[6];
    await act(async () => {
      wsRej.onopen?.();
      wsRej.onmessage?.({ data: JSON.stringify({ type: 'connection_established', session_id: 'dash:admin:rej' }) });
      await Promise.resolve();
    });
    uRej();

    window.sessionStorage.setItem('monika.agentChat.sessionId', 'dash:admin:late');
    let resolveUnmounted!: (rows: unknown[]) => void;
    sessionMsgsSpy.mockImplementationOnce(
      () =>
        new Promise((res) => {
          resolveUnmounted = res;
        }) as never,
    );
    const { unmount: uLate } = renderHook(() => useAgentChatWs());
    await act(async () => {
      await vi.advanceTimersByTimeAsync(0);
    });
    const wsLate = MockChatWebSocket.instances[7];
    act(() => {
      wsLate.onopen?.();
      wsLate.onmessage?.({ data: JSON.stringify({ type: 'connection_established', session_id: 'dash:admin:late' }) });
    });
    uLate();
    await act(async () => {
      resolveUnmounted([]);
      await Promise.resolve();
    });
  });

  it('pauses on 401/403 without opening WS, wakes on auth change, enforces 1008 cap even with onopen, and guards races', async () => {
    vi.spyOn(Math, 'random').mockReturnValue(0);
    const ticketSpy = vi
      .spyOn(api, 'createWsTicket')
      .mockRejectedValueOnce(new ApiError('Forbidden', 403))
      .mockResolvedValueOnce({ ticket: 'chat-authed-tkt', role: 'operator' } as never);

    const { result, unmount } = renderHook(() => useAgentChatWs());
    await act(async () => {
      await vi.advanceTimersByTimeAsync(0);
    });
    expect(MockChatWebSocket.instances).toHaveLength(0);
    expect(result.current.wsConnected).toBe(false);

    await act(async () => {
      await vi.advanceTimersByTimeAsync(60_000);
    });
    expect(ticketSpy).toHaveBeenCalledTimes(1);

    act(() => {
      setStoredToken('chat-token-ok', 'memory');
    });
    await act(async () => {
      await vi.advanceTimersByTimeAsync(0);
    });
    expect(MockChatWebSocket.instances).toHaveLength(1);
    const wsAuthed = MockChatWebSocket.instances[0];
    act(() => {
      wsAuthed.onopen?.();
    });
    expect(result.current.wsConnected).toBe(true);

    act(() => {
      clearStoredToken();
    });
    expect(wsAuthed.close).toHaveBeenCalled();
    expect(result.current.wsConnected).toBe(false);
    unmount();

    // Non-auth failure with empty token triggers retry_backoff without opening WS
    MockChatWebSocket.instances = [];
    ticketSpy
      .mockResolvedValueOnce({ ticket: '' } as never)
      .mockResolvedValueOnce({ ticket: 'chat-recovered', role: 'admin' } as never);
    const { unmount: unmountRetry } = renderHook(() => useAgentChatWs());
    await act(async () => {
      await vi.advanceTimersByTimeAsync(0);
    });
    expect(MockChatWebSocket.instances).toHaveLength(0);
    await act(async () => {
      await vi.advanceTimersByTimeAsync(1500);
    });
    expect(MockChatWebSocket.instances).toHaveLength(1);
    unmountRetry();

    // In-band onopen + 1008 x5 stops at 5 instead of resetting reconnectAttempts in onopen
    MockChatWebSocket.instances = [];
    setStoredToken('chat-inband-key', 'memory');
    ticketSpy.mockRejectedValue(new Error('ticket endpoint down'));
    const { result: capRes, unmount: unmountCap } = renderHook(() => useAgentChatWs());
    await act(async () => {
      await vi.advanceTimersByTimeAsync(0);
    });
    for (let i = 0; i < 4; i++) {
      const sock = MockChatWebSocket.instances[MockChatWebSocket.instances.length - 1];
      act(() => {
        sock.onopen?.();
      });
      expect(capRes.current.wsConnected).toBe(false);
      act(() => {
        sock.onclose?.({ code: 1008 });
      });
      await act(async () => {
        await vi.advanceTimersByTimeAsync(15_000);
      });
    }
    expect(MockChatWebSocket.instances).toHaveLength(5);
    act(() => {
      MockChatWebSocket.instances[4].onopen?.();
      MockChatWebSocket.instances[4].onclose?.({ code: 1008 });
    });
    await act(async () => {
      await vi.advanceTimersByTimeAsync(60_000);
    });
    expect(MockChatWebSocket.instances).toHaveLength(5);

    // Non-OPEN readyState on in-band onopen skips send; connection_established resets attempts and sets connected
    act(() => {
      setStoredToken('chat-good', 'memory');
    });
    await act(async () => {
      await vi.advanceTimersByTimeAsync(0);
    });
    const sock6 = MockChatWebSocket.instances[5];
    sock6.readyState = MockChatWebSocket.CLOSED;
    act(() => {
      sock6.onopen?.();
    });
    expect(sock6.send).not.toHaveBeenCalledWith(expect.stringContaining('authenticate'));
    sock6.readyState = MockChatWebSocket.OPEN;
    act(() => {
      sock6.onmessage?.({ data: JSON.stringify({ type: 'connection_established', seq: 1 }) });
    });
    expect(capRes.current.wsConnected).toBe(true);
    unmountCap();

    // Superseded connectGen ignores stale pending ticket
    MockChatWebSocket.instances = [];
    let resolveSuperseded!: (v: { ticket: string }) => void;
    ticketSpy
      .mockImplementationOnce(
        () =>
          new Promise((resolve) => {
            resolveSuperseded = resolve as (v: { ticket: string }) => void;
          }),
      )
      .mockResolvedValueOnce({ ticket: 'chat-newer-tkt' } as never);
    const { unmount: unmountSup } = renderHook(() => useAgentChatWs());
    act(() => {
      setStoredToken('chat-supersede', 'memory');
    });
    await act(async () => {
      await vi.advanceTimersByTimeAsync(0);
    });
    expect(MockChatWebSocket.instances).toHaveLength(1);
    expect(MockChatWebSocket.instances[0].url).toContain('ticket=chat-newer-tkt');
    await act(async () => {
      resolveSuperseded({ ticket: 'chat-stale-tkt' });
      await Promise.resolve();
    });
    expect(MockChatWebSocket.instances).toHaveLength(1);
    unmountSup();
  });

  it('syncs tierModels on live config_updated WS events and handles RESUME_CHAT_SESSION_EVENT', async () => {
    setStoredToken('chat-sync-token', 'memory');
    vi.spyOn(api, 'createWsTicket').mockResolvedValue({ ticket: 'chat-sync-tkt' } as never);
    const { result, unmount } = renderHook(() => useAgentChatWs());
    await act(async () => {
      await vi.advanceTimersByTimeAsync(0);
    });
    const ws = MockChatWebSocket.instances[0];
    act(() => {
      ws.onopen?.();
      ws.onmessage?.({
        data: JSON.stringify({
          type: 'config_updated',
          tier_models: { fast: 'fast-v2', medium: 'med-v2' },
        }),
      });
    });
    expect(result.current.tierModels).toEqual({ fast: 'fast-v2', medium: 'med-v2' });

    act(() => {
      ws.onmessage?.({
        data: JSON.stringify({
          type: 'config_updated',
          data: { tier_models: { fast: 'fast-v3', deep: 'deep-v3' } },
        }),
      });
      ws.onmessage?.({
        data: JSON.stringify({ type: 'config_updated', data: {} }),
      });
    });
    expect(result.current.tierModels).toEqual({ fast: 'fast-v3', deep: 'deep-v3' });

    // Empty resume event is ignored; valid resume reconnects to target session_id
    act(() => {
      window.dispatchEvent(new CustomEvent(RESUME_CHAT_SESSION_EVENT, { detail: { sessionId: '  ' } }));
    });
    expect(MockChatWebSocket.instances).toHaveLength(1);

    act(() => {
      requestResumeChatSession('dash:admin:resumed99');
    });
    await act(async () => {
      await vi.advanceTimersByTimeAsync(0);
    });
    expect(result.current.sessionId).toBe('dash:admin:resumed99');
    expect(MockChatWebSocket.instances[MockChatWebSocket.instances.length - 1].url).toContain(
      'session_id=dash%3Aadmin%3Aresumed99',
    );

    // P2-D: ui_command dispatches to dashboardStore & responds with ui_state ACK when WS is OPEN
    const latestWs = MockChatWebSocket.instances[MockChatWebSocket.instances.length - 1];
    latestWs.send.mockClear();
    act(() => {
      latestWs.onopen?.();
      latestWs.onmessage?.({
        data: JSON.stringify({
          type: 'ui_command',
          command_id: 'uicmd-test-1',
          action: 'set_theme',
          theme: 'dark',
        }),
      });
    });
    expect(latestWs.send).toHaveBeenCalledWith(expect.stringContaining('"type":"ui_state"'));
    expect(latestWs.send).toHaveBeenCalledWith(expect.stringContaining('"command_id":"uicmd-test-1"'));

    // ui_command while socket CLOSED applies state locally without attempting send()
    latestWs.send.mockClear();
    latestWs.readyState = MockChatWebSocket.CLOSED;
    act(() => {
      latestWs.onmessage?.({
        data: JSON.stringify({
          type: 'ui_command',
          command_id: 'uicmd-test-2',
          action: 'set_theme',
          theme: 'light',
        }),
      });
    });
    expect(latestWs.send).not.toHaveBeenCalled();

    // P3-D: open_approvals hydration across reload, approval_resolved clearing, and attachment sendMessage
    latestWs.readyState = MockChatWebSocket.OPEN;
    act(() => {
      latestWs.onmessage?.({
        data: JSON.stringify({
          type: 'open_approvals',
          requests: [
            {
              action_id: 'reloaded-act-1',
              action_type: 'place_order',
              description: 'BUY XAUUSD 0.1',
              params: { symbol: 'XAUUSD', volume: 0.1 },
            },
            {
              token: 'reloaded-act-2',
              details: { symbol: 'EURUSD', volume: 0.2 },
            },
            { action_id: '' },
          ],
        }),
      });
    });
    expect(result.current.messages.some((m) => m.pendingAction?.action_id === 'reloaded-act-1')).toBe(true);
    expect(result.current.messages.some((m) => m.pendingAction?.action_id === 'reloaded-act-2')).toBe(true);

    // Duplicate / empty open_approvals skipped cleanly + approval_resolved clears active card (and handles missing id/status)
    act(() => {
      latestWs.onmessage?.({
        data: JSON.stringify({
          type: 'open_approvals',
        }),
      });
      latestWs.onmessage?.({
        data: JSON.stringify({
          type: 'open_approvals',
          requests: [{ action_id: '' }],
        }),
      });
      latestWs.onmessage?.({
        data: JSON.stringify({
          type: 'open_approvals',
          requests: [{ id: 'reloaded-act-1' }],
        }),
      });
      latestWs.onmessage?.({
        data: JSON.stringify({
          type: 'approval_resolved',
        }),
      });
      latestWs.onmessage?.({
        data: JSON.stringify({
          type: 'approval_resolved',
          action_id: 'reloaded-act-1',
        }),
      });
    });
    const resolvedCard = result.current.messages.find((m) => m.id === 'appr-reloaded-act-1');
    expect(resolvedCard?.pendingAction).toBeUndefined();
    expect(resolvedCard?.text).toContain('[Resolved: RESOLVED]');

    // sendMessage with empty text + attachment covers filename/kind fallbacks cleanly too
    latestWs.send.mockClear();
    act(() => {
      result.current.sendMessage('  ', 'auto', [
        {
          upload_id: 'doc_123',
          locator: 'spill/doc_123.json',
          mime_type: 'application/pdf',
          bytes_total: 100,
          width: 0,
          height: 0,
          sha256: 'abc',
          kind: 'document',
          filename: 'fomc.pdf',
          meta_label: '2 pages',
        },
        {
          upload_id: 'img_no_meta',
          locator: 'spill/img_no_meta.png',
          mime_type: 'image/png',
          bytes_total: 50,
          width: 10,
          height: 10,
          sha256: 'def',
        },
      ]);
    });
    expect(latestWs.send).toHaveBeenCalledWith(expect.stringContaining('"upload_id":"doc_123"'));

    // Also cover open_approvals merge both when open_approvals arrives BEFORE sessionMessages resolves AND when user already typed
    window.sessionStorage.setItem('monika.agentChat.sessionId', 'dash:admin:hydrate_appr');
    let resolveHist!: (rows: Array<{ role: string; message: string; timestamp?: string }>) => void;
    vi.spyOn(api, 'sessionMessages').mockImplementationOnce(
      () =>
        new Promise((res) => {
          resolveHist = res;
        }) as never,
    );
    const { result: resHydrate, unmount: uHydrate } = renderHook(() => useAgentChatWs());
    await act(async () => {
      await vi.advanceTimersByTimeAsync(0);
    });
    const wsHyd = MockChatWebSocket.instances[MockChatWebSocket.instances.length - 1];
    act(() => {
      wsHyd.onopen?.();
      wsHyd.onmessage?.({ data: JSON.stringify({ type: 'connection_established', session_id: 'dash:admin:hydrate_appr' }) });
      wsHyd.onmessage?.({
        data: JSON.stringify({
          type: 'open_approvals',
          requests: [{ action_id: 'hyd-1', action_type: 'place_order', description: 'BUY' }],
        }),
      });
    });
    await act(async () => {
      resolveHist([{ role: 'user', message: 'Check XAUUSD' }]);
      await Promise.resolve();
    });
    expect(resHydrate.current.messages.some((m) => m.text === 'Check XAUUSD')).toBe(true);
    expect(resHydrate.current.messages.some((m) => m.pendingAction?.action_id === 'hyd-1')).toBe(true);
    uHydrate();

    // And case where open_approvals arrives first with an extra unrendered openApprovalsRef entry
    window.sessionStorage.setItem('monika.agentChat.sessionId', 'dash:admin:hydrate_userfirst');
    let resolveHist2!: (rows: Array<{ role: string; message: string; timestamp?: string }>) => void;
    vi.spyOn(api, 'sessionMessages').mockImplementationOnce(
      () =>
        new Promise((res) => {
          resolveHist2 = res;
        }) as never,
    );
    const { result: resUFirst, unmount: uUFirst } = renderHook(() => useAgentChatWs());
    await act(async () => {
      await vi.advanceTimersByTimeAsync(0);
    });
    const wsUFirst = MockChatWebSocket.instances[MockChatWebSocket.instances.length - 1];
    act(() => {
      wsUFirst.onopen?.();
      resUFirst.current.sendMessage('User already sent before history resolved');
      wsUFirst.onmessage?.({ data: JSON.stringify({ type: 'connection_established', session_id: 'dash:admin:hydrate_userfirst' }) });
    });
    await act(async () => {
      resolveHist2([{ role: 'user', message: 'Older history' }]);
      await Promise.resolve();
    });
    expect(resUFirst.current.messages.some((m) => m.text.includes('User already sent'))).toBe(true);
    uUFirst();

    unmount();
  });

  it('stays idle when zeroNodeIdle is active, resets & reconnects on NODE_CHANGED_EVENT, and resolves relative download URLs against active node', async () => {
    nodeRegistry.resetForTests();
    nodeRegistry.setRemoteOnlyMode(true);
    vi.spyOn(api, 'createWsTicket').mockResolvedValue({ ticket: 'chat-node-tkt' } as never);
    setStoredToken('mkd_chat_tok', 'memory');

    const { result, unmount } = renderHook(() => useAgentChatWs());
    await act(async () => {
      await vi.advanceTimersByTimeAsync(0);
    });
    expect(MockChatWebSocket.instances).toHaveLength(0);

    // NODE_CHANGED_EVENT while still idle -> remains idle
    act(() => {
      window.dispatchEvent(new CustomEvent(NODE_CHANGED_EVENT, { detail: { nodeId: null } }));
    });
    await act(async () => {
      await vi.advanceTimersByTimeAsync(0);
    });
    expect(MockChatWebSocket.instances).toHaveLength(0);

    // Switch to remote VPS node -> connects & resolves relative https URL against node endpoint
    nodeRegistry.setRemoteOnlyMode(false);
    await nodeRegistry.upsertNode(
      {
        nodeId: 'nd_chat_vps',
        label: 'Chat VPS',
        mode: 'vps',
        endpoints: ['https://chat-vps.ts.net'],
        authKind: 'device_token',
      },
      'mkd_chat_tok',
    );
    await act(async () => {
      await nodeRegistry.switchActiveNode('nd_chat_vps');
      await vi.advanceTimersByTimeAsync(0);
    });
    const activeWs = MockChatWebSocket.instances[MockChatWebSocket.instances.length - 1];
    expect(activeWs.url).toContain('wss://chat-vps.ts.net/ws/agent-chat');

    act(() => {
      activeWs.onopen?.();
      activeWs.onmessage?.({
        data: JSON.stringify({
          type: 'file_download',
          url: '/api/v1/reports/daily.pdf',
          filename: 'daily.pdf',
        }),
      });
    });
    expect(result.current.messages.some((m) => m.file_download?.url === 'https://chat-vps.ts.net/api/v1/reports/daily.pdf')).toBe(true);

    // Node without endpoints falls back to endpoints[0] / window.location.origin cleanly
    await nodeRegistry.upsertNode({
      nodeId: 'nd_chat_empty',
      label: 'EmptyEP',
      mode: 'local',
      endpoints: [],
      authKind: 'local_dpapi',
    });
    await act(async () => {
      await nodeRegistry.switchActiveNode('nd_chat_empty');
      await vi.advanceTimersByTimeAsync(0);
    });
    expect(result.current.messages).toEqual([]);

    unmount();
    nodeRegistry.resetForTests();
  });

  it('recovers with reconnect backoff when openNativeAwareWebSocket throws synchronously', async () => {
    vi.spyOn(api, 'createWsTicket').mockResolvedValue({ ticket: 'chat-retry-tkt' } as never);
    vi.spyOn(Math, 'random').mockReturnValue(0);
    let attempts = 0;
    class ThrowingOnceWs extends MockChatWebSocket {
      constructor(url: string) {
        attempts += 1;
        if (attempts === 1) {
          throw new Error('pinned ws init failure');
        }
        super(url);
      }
    }
    vi.stubGlobal('WebSocket', ThrowingOnceWs as unknown as typeof WebSocket);

    const { result, unmount } = renderHook(() => useAgentChatWs());
    await act(async () => {
      await vi.advanceTimersByTimeAsync(0);
    });
    expect(attempts).toBe(1);
    expect(result.current.wsConnected).toBe(false);

    await act(async () => {
      await vi.advanceTimersByTimeAsync(2000);
    });
    expect(attempts).toBe(2);
    expect(MockChatWebSocket.instances).toHaveLength(1);
    unmount();
  });
});
