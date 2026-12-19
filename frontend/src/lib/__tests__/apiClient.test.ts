import { afterEach, beforeEach, describe, expect, it, vi } from 'vitest';
import {
  AUTH_TOKEN_CHANGED_EVENT,
  ApiError,
  apiDel,
  apiGet,
  apiGetText,
  apiPatch,
  apiPost,
  apiPostForm,
  apiPut,
  clearStoredToken,
  ensureLocalSessionToken,
  getHeaders,
  getStoredToken,
  isAuthStatusError,
  requestNodeDirect,
  setStoredToken,
  setTokenStorageType,
  type TokenStorageType,
} from '../apiClient';
import { createWebAdapter, resetNativeBridge, setNativeBridge } from '../nativeBridge';
import { NODE_MISMATCH_EVENT, nodeRegistry } from '../nodeRegistry';

describe('apiClient token storage and HTTP helpers', () => {
  beforeEach(() => {
    vi.restoreAllMocks();
    vi.unstubAllGlobals();
    localStorage.clear();
    sessionStorage.clear();
    resetNativeBridge();
    nodeRegistry.resetForTests();
    setTokenStorageType('session');
    clearStoredToken();
  });

  afterEach(() => {
    vi.unstubAllGlobals();
    localStorage.clear();
    sessionStorage.clear();
    resetNativeBridge();
    nodeRegistry.resetForTests();
    setTokenStorageType('session');
    clearStoredToken();
  });

  it('stores and retrieves tokens in sessionStorage by default and clears legacy localStorage', () => {
    localStorage.setItem('dashboard_api_key', 'legacy-secret');
    expect(getStoredToken()).toBe('');
    expect(localStorage.getItem('dashboard_api_key')).toBeNull();

    setStoredToken('session-tok-1');
    expect(sessionStorage.getItem('dashboard_api_key')).toBe('session-tok-1');
    expect(localStorage.getItem('dashboard_api_key')).toBeNull();
    expect(getStoredToken()).toBe('session-tok-1');

    // Read directly from sessionStorage when in-memory token is absent (simulate reload)
    const saved = sessionStorage.getItem('dashboard_api_key');
    clearStoredToken();
    sessionStorage.setItem('dashboard_api_key', saved!);
    expect(getStoredToken()).toBe('session-tok-1');
  });

  it('supports memory-only token storage and ignores unknown storage types cleanly', () => {
    setStoredToken('initial-sess', 'session');
    setTokenStorageType('memory');
    setStoredToken('mem-tok-2');
    expect(sessionStorage.getItem('dashboard_api_key')).toBeNull();
    expect(getStoredToken()).toBe('mem-tok-2');

    setStoredToken('mem-tok-3', 'unknown' as TokenStorageType);
    expect(getStoredToken()).toBe('mem-tok-3');

    clearStoredToken();
    expect(getStoredToken()).toBe('');
  });

  it('handles storage exceptions and SSR window === undefined gracefully', () => {
    const spyGet = vi.spyOn(Storage.prototype, 'getItem').mockImplementation(() => {
      throw new Error('storage blocked');
    });
    const spySet = vi.spyOn(Storage.prototype, 'setItem').mockImplementation(() => {
      throw new Error('storage blocked');
    });
    const spyRemove = vi.spyOn(Storage.prototype, 'removeItem').mockImplementation(() => {
      throw new Error('storage blocked');
    });

    expect(getStoredToken()).toBe('');
    expect(() => setStoredToken('tok-blocked', 'session')).not.toThrow();
    expect(getStoredToken()).toBe('tok-blocked');
    expect(() => clearStoredToken()).not.toThrow();
    expect(getStoredToken()).toBe('');

    spyGet.mockRestore();
    spySet.mockRestore();
    spyRemove.mockRestore();

    const originalWindow = globalThis.window;
    vi.stubGlobal('window', undefined);
    try {
      expect(getStoredToken()).toBe('');
      setStoredToken('ssr-token');
      expect(getStoredToken()).toBe('ssr-token');
      clearStoredToken();
      expect(getStoredToken()).toBe('');
    } finally {
      vi.stubGlobal('window', originalWindow);
    }
  });

  it('builds request headers with X-API-Key only when token exists', () => {
    expect(getHeaders()).toEqual({ 'Content-Type': 'application/json' });
    setStoredToken('api-key-99', 'memory');
    expect(getHeaders()).toEqual({
      'Content-Type': 'application/json',
      'X-API-Key': 'api-key-99',
    });
  });

  it('apiGet handles success, HTTP errors, and dispatches auth error events ONLY on 401 (never passive 403)', async () => {
    const authListener = vi.fn();
    window.addEventListener('dashboard-auth-error', authListener);

    const fetchMock = vi
      .fn()
      .mockResolvedValueOnce({
        ok: true,
        status: 200,
        json: async () => ({ healthy: true }),
      })
      .mockResolvedValueOnce({ ok: false, status: 401 })
      .mockResolvedValueOnce({ ok: false, status: 403 })
      .mockResolvedValueOnce({ ok: false, status: 500 });
    vi.stubGlobal('fetch', fetchMock);

    await expect(apiGet<{ healthy: boolean }>('/health')).resolves.toEqual({ healthy: true });
    expect(fetchMock).toHaveBeenNthCalledWith(1, '/api/v1/health', {
      headers: { 'Content-Type': 'application/json' },
      credentials: 'same-origin',
      signal: expect.any(AbortSignal),
    });

    await expect(apiGet('/overview')).rejects.toThrow('API /overview: 401');
    await expect(apiGet('/overview')).rejects.toThrow('API /overview: 403');
    await expect(apiGet('/overview')).rejects.toThrow('API /overview: 500');

    expect(authListener).toHaveBeenCalledTimes(1);
    expect((authListener.mock.calls[0][0] as CustomEvent).detail).toEqual({ status: 401 });

    // Window undefined check in notifyAuthErrorIfNeeded
    const originalWindow = globalThis.window;
    vi.stubGlobal('window', undefined);
    try {
      fetchMock.mockResolvedValueOnce({ ok: false, status: 401 });
      await expect(apiGet('/overview')).rejects.toThrow('API /overview: 401');
    } finally {
      vi.stubGlobal('window', originalWindow);
    }

    window.removeEventListener('dashboard-auth-error', authListener);
  });

  it('apiPost, apiPut, and apiDel handle payloads and error detail/message/fallback extraction', async () => {
    const fetchMock = vi
      .fn()
      // apiPost success with body
      .mockResolvedValueOnce({ ok: true, status: 200, json: async () => ({ id: 1 }) })
      // apiPost success without body
      .mockResolvedValueOnce({ ok: true, status: 200, json: async () => ({ id: 2 }) })
      // apiPost error with detail
      .mockResolvedValueOnce({ ok: false, status: 400, json: async () => ({ detail: 'Bad order' }) })
      // apiPost error with message
      .mockResolvedValueOnce({ ok: false, status: 422, json: async () => ({ message: 'Validation failed' }) })
      // apiPost error with unparseable json
      .mockResolvedValueOnce({ ok: false, status: 502, json: async () => Promise.reject(new Error('bad json')) })
      // apiPut success with body
      .mockResolvedValueOnce({ ok: true, status: 200, json: async () => ({ updated: true }) })
      // apiPut success without body
      .mockResolvedValueOnce({ ok: true, status: 200, json: async () => ({ updated: false }) })
      // apiPut error with detail, message, fallback
      .mockResolvedValueOnce({ ok: false, status: 409, json: async () => ({ detail: 'Conflict' }) })
      .mockResolvedValueOnce({ ok: false, status: 409, json: async () => ({ message: 'Conflict msg' }) })
      .mockResolvedValueOnce({ ok: false, status: 500, json: async () => Promise.reject(new Error('invalid')) })
      // apiDel success
      .mockResolvedValueOnce({ ok: true, status: 200, json: async () => ({ deleted: true }) })
      // apiDel error with detail, message, fallback
      .mockResolvedValueOnce({ ok: false, status: 404, json: async () => ({ detail: 'Not found' }) })
      .mockResolvedValueOnce({ ok: false, status: 404, json: async () => ({ message: 'Missing' }) })
      .mockResolvedValueOnce({ ok: false, status: 503, json: async () => Promise.reject(new Error('oops')) })
      // apiPatch success with & without body
      .mockResolvedValueOnce({ ok: true, status: 200, json: async () => ({ patched: true }) })
      .mockResolvedValueOnce({ ok: true, status: 200, json: async () => ({ patched: false }) });

    vi.stubGlobal('fetch', fetchMock);

    await expect(apiPost('/orders', { qty: 1 })).resolves.toEqual({ id: 1 });
    await expect(apiPost('/ping')).resolves.toEqual({ id: 2 });
    expect(fetchMock.mock.calls[0][1].body).toBe('{"qty":1}');
    expect(fetchMock.mock.calls[1][1].body).toBeUndefined();

    await expect(apiPost('/orders', {})).rejects.toThrow('Bad order');
    await expect(apiPost('/orders', {})).rejects.toThrow('Validation failed');
    await expect(apiPost('/orders', {})).rejects.toThrow('API POST /orders: 502');

    await expect(apiPut('/cfg', { a: 1 })).resolves.toEqual({ updated: true });
    await expect(apiPut('/cfg')).resolves.toEqual({ updated: false });
    expect(fetchMock.mock.calls[6][1].body).toBeUndefined();

    await expect(apiPut('/cfg', {})).rejects.toThrow('Conflict');
    await expect(apiPut('/cfg', {})).rejects.toThrow('Conflict msg');
    await expect(apiPut('/cfg', {})).rejects.toThrow('API PUT /cfg: 500');

    await expect(apiDel('/item/1')).resolves.toEqual({ deleted: true });
    await expect(apiDel('/item/2')).rejects.toThrow('Not found');
    await expect(apiDel('/item/3')).rejects.toThrow('Missing');
    await expect(apiDel('/item/4')).rejects.toThrow('API DELETE /item/4: 503');

    await expect(apiPatch('/role/chat_fast', { primary: 'gemini-flash' })).resolves.toEqual({ patched: true });
    await expect(apiPatch('/role/chat_fast')).resolves.toEqual({ patched: false });
  });

  it('apiGetText returns text payload and dispatches auth error events on HTTP failure', async () => {
    const authListener = vi.fn();
    window.addEventListener('dashboard-auth-error', authListener);
    const fetchMock = vi
      .fn()
      .mockResolvedValueOnce({ ok: true, status: 200, text: async () => 'id,symbol\n1,EURUSD\n' })
      .mockResolvedValueOnce({ ok: false, status: 401 })
      .mockResolvedValueOnce({ ok: false, status: 500 });
    vi.stubGlobal('fetch', fetchMock);

    await expect(apiGetText('/trades/history/export')).resolves.toContain('EURUSD');
    await expect(apiGetText('/trades/history/export')).rejects.toThrow('API /trades/history/export: 401');
    await expect(apiGetText('/trades/history/export')).rejects.toThrow('API /trades/history/export: 500');
    expect(authListener).toHaveBeenCalledTimes(1);
    window.removeEventListener('dashboard-auth-error', authListener);
  });

  it('ensureLocalSessionToken short-circuits when token exists and handles local-session responses', async () => {
    const fetchMock = vi.fn();
    vi.stubGlobal('fetch', fetchMock);

    setStoredToken('already-present', 'memory');
    await expect(ensureLocalSessionToken()).resolves.toBe(true);
    expect(fetchMock).not.toHaveBeenCalled();

    clearStoredToken();
    fetchMock.mockResolvedValueOnce({ ok: true });
    await expect(ensureLocalSessionToken()).resolves.toBe(true);
    expect(fetchMock).toHaveBeenCalledWith('/api/v1/auth/local-session', {
      method: 'POST',
      credentials: 'same-origin',
    });

    fetchMock.mockResolvedValueOnce({ ok: false });
    await expect(ensureLocalSessionToken()).resolves.toBe(false);

    fetchMock.mockRejectedValueOnce(new Error('network error'));
    await expect(ensureLocalSessionToken()).resolves.toBe(false);
  });

  it('tracks ApiError HTTP status, isAuthStatusError, and AUTH_TOKEN_CHANGED_EVENT notifications', () => {
    const events: Array<boolean> = [];
    const onChanged = (ev: Event) => {
      events.push(Boolean((ev as CustomEvent<{ hasToken?: boolean }>).detail?.hasToken));
    };
    window.addEventListener(AUTH_TOKEN_CHANGED_EVENT, onChanged);
    try {
      setStoredToken('tok-1', 'memory');
      setStoredToken('', 'memory');
      clearStoredToken();
      expect(events).toEqual([true, false, false]);
    } finally {
      window.removeEventListener(AUTH_TOKEN_CHANGED_EVENT, onChanged);
    }

    expect(isAuthStatusError(new ApiError('unauth', 401))).toBe(true);
    expect(isAuthStatusError(new ApiError('forbidden', 403))).toBe(true);
    expect(isAuthStatusError(new ApiError('server', 500))).toBe(false);
    expect(isAuthStatusError(new Error('plain'))).toBe(false);
  });

  it('apiPostForm sends multipart FormData with X-API-Key header and handles HTTP error branches', async () => {
    setStoredToken('form-tok', 'memory');
    const fetchMock = vi
      .fn()
      .mockResolvedValueOnce({
        ok: true,
        status: 200,
        json: async () => ({ upload_id: 'u1' }),
      })
      .mockResolvedValueOnce({
        ok: false,
        status: 400,
        json: async () => ({ detail: 'Bad file format' }),
      })
      .mockResolvedValueOnce({
        ok: false,
        status: 401,
        json: async () => {
          throw new Error('non-json');
        },
      });
    vi.stubGlobal('fetch', fetchMock);

    const fd = new FormData();
    fd.append('session_id', 's1');
    await expect(apiPostForm('/uploads', fd)).resolves.toEqual({ upload_id: 'u1' });
    expect(fetchMock.mock.calls[0][1].headers).toEqual({ 'X-API-Key': 'form-tok' });
    await expect(apiPostForm('/uploads', fd)).rejects.toThrow('Bad file format');
    clearStoredToken();
    await expect(apiPostForm('/uploads', fd)).rejects.toThrow('API POST /uploads: 401');
  });

  it('supports multi-node X-Device-Token, X-Monika-Target-Node-Id, 409 mismatch, pinnedFetch, and requestNodeDirect', async () => {
    const pinnedFetchMock = vi.fn().mockResolvedValue({
      ok: true,
      status: 200,
      json: async () => ({ status: 'ok' }),
    });
    setNativeBridge({
      ...createWebAdapter(),
      getPlatform: () => 'tauri-windows',
      pinnedFetch: pinnedFetchMock,
    });

    await nodeRegistry.upsertNode(
      {
        nodeId: 'nd_vps1',
        label: 'VPS',
        mode: 'vps',
        endpoints: ['https://vps1.ts.net'],
        certPinSha256: 'pin-vps1',
        authKind: 'device_token',
      },
      'mkd_remote_123',
    );
    expect(getStoredToken()).toBe('mkd_remote_123');
    setStoredToken('mkd_updated_456');
    expect(getHeaders({ isMutation: true, endpoint: 'orders' })).toEqual({
      'Content-Type': 'application/json',
      'X-Device-Token': 'mkd_updated_456',
      'X-Monika-Target-Node-Id': 'nd_vps1',
    });
    expect(getHeaders({ isMutation: true, endpoint: '/remote/pair/exchange' })).not.toHaveProperty(
      'X-Monika-Target-Node-Id',
    );
    expect(getHeaders({ isMutation: true })).toHaveProperty('X-Monika-Target-Node-Id', 'nd_vps1');

    // device_token authKind even with non-mkd_ token routes via X-Device-Token
    setStoredToken('non-prefix-dev-tok');
    expect(getHeaders()).toHaveProperty('X-Device-Token', 'non-prefix-dev-tok');

    await expect(apiGet('overview')).resolves.toEqual({ status: 'ok' });
    expect(pinnedFetchMock).toHaveBeenCalledWith(
      'https://vps1.ts.net/api/v1/overview',
      expect.objectContaining({
        credentials: 'omit',
        certPinSha256: 'pin-vps1',
      }),
    );

    // 409 Target node mismatch event on apiRequest & apiPostForm
    const mismatchEvents: string[] = [];
    const onMismatch = (ev: Event) => {
      mismatchEvents.push((ev as CustomEvent<{ detail: string }>).detail.detail);
    };
    window.addEventListener(NODE_MISMATCH_EVENT, onMismatch);
    pinnedFetchMock
      .mockResolvedValueOnce({
        ok: false,
        status: 409,
        json: async () => ({ detail: "Target node mismatch: request targeted 'nd_vps1', active node is 'nd_other'." }),
      })
      .mockResolvedValueOnce({
        ok: false,
        status: 409,
        json: async () => ({ detail: "Target node mismatch: upload wrong node" }),
      });

    await expect(apiPost('/actions/pause', {})).rejects.toThrow(/Target node mismatch/);
    const fd = new FormData();
    await expect(apiPostForm('/uploads', fd)).rejects.toThrow(/Target node mismatch/);
    expect(mismatchEvents).toHaveLength(2);
    window.removeEventListener(NODE_MISMATCH_EVENT, onMismatch);

    // clearStoredToken on active node clears node token cleanly
    clearStoredToken();
    expect(getStoredToken()).toBe('');

    // ensureLocalSessionToken skips VPS / zero-node-idle and attaches signal on local multi-node with pin
    await expect(ensureLocalSessionToken()).resolves.toBe(false);
    await nodeRegistry.removeNode('nd_vps1');
    expect(await ensureLocalSessionToken()).toBe(false); // zeroNodeIdle on tauri-windows

    await nodeRegistry.upsertNode({
      nodeId: 'nd_local_pin',
      label: 'LocalPinned',
      mode: 'local',
      endpoints: ['https://127.0.0.1:8443'],
      certPinSha256: 'pin-local',
      authKind: 'local_dpapi',
    });
    pinnedFetchMock.mockResolvedValueOnce({ ok: true });
    await expect(ensureLocalSessionToken()).resolves.toBe(true);
    expect(pinnedFetchMock).toHaveBeenLastCalledWith(
      'https://127.0.0.1:8443/api/v1/auth/local-session',
      expect.objectContaining({
        method: 'POST',
        signal: expect.any(AbortSignal),
        certPinSha256: 'pin-local',
      }),
    );

    // ensureLocalSessionToken without pin uses standard fetch with signal when nodes.length > 0
    await nodeRegistry.upsertNode({
      nodeId: 'nd_local_plain',
      label: 'LocalPlain',
      mode: 'local',
      endpoints: ['http://127.0.0.1:8000'],
      authKind: 'local_dpapi',
    });
    await nodeRegistry.switchActiveNode('nd_local_plain');
    const plainFetchMock = vi.fn().mockResolvedValue({ ok: true });
    vi.stubGlobal('fetch', plainFetchMock);
    await expect(ensureLocalSessionToken()).resolves.toBe(true);
    expect(plainFetchMock).toHaveBeenLastCalledWith(
      'http://127.0.0.1:8000/api/v1/auth/local-session',
      expect.objectContaining({ signal: expect.any(AbortSignal) }),
    );

    // requestNodeDirect across GET/POST, tokens, targetNodeId, pinnedFetch & error branches
    pinnedFetchMock.mockResolvedValueOnce({ ok: true, status: 200, json: async () => ({ device_id: 'dev_1' }) });
    await expect(
      requestNodeDirect('https://vps2.ts.net', 'remote/pair/exchange', {
        method: 'POST',
        body: { otp_code: '1234-5678' },
        token: 'mkd_direct',
        targetNodeId: 'nd_vps2',
        certPinSha256: 'pin2',
      }),
    ).resolves.toEqual({ device_id: 'dev_1' });

    plainFetchMock
      .mockResolvedValueOnce({ ok: true, status: 200, json: async () => ({ ok: true }) })
      .mockResolvedValueOnce({ ok: false, status: 429, json: async () => ({ detail: 'Locked' }) })
      .mockResolvedValueOnce({ ok: false, status: 400, json: async () => ({ message: 'Bad body' }) })
      .mockResolvedValueOnce({ ok: false, status: 500, json: async () => Promise.reject(new Error('bad json')) });

    await expect(
      requestNodeDirect('http://127.0.0.1:8000', '/remote/config/apply-sync', {
        method: 'POST',
        body: { dry_run: true },
        token: 'owner-api-key',
        targetNodeId: 'nd_local_plain',
      }),
    ).resolves.toEqual({ ok: true });
    expect(plainFetchMock.mock.calls[1][1].headers).toEqual({
      'Content-Type': 'application/json',
      'X-API-Key': 'owner-api-key',
      'X-Monika-Target-Node-Id': 'nd_local_plain',
    });

    await expect(requestNodeDirect('http://127.0.0.1:8000', '/remote/node/identity')).rejects.toThrow('Locked');
    await expect(requestNodeDirect('http://127.0.0.1:8000', '/remote/node/identity')).rejects.toThrow('Bad body');
    await expect(requestNodeDirect('http://127.0.0.1:8000', '/remote/node/identity')).rejects.toThrow(
      'API GET /remote/node/identity: 500',
    );
  });

  it('combines abort signals cleanly when AbortSignal.any is unavailable', async () => {
    const fetchMock = vi.fn().mockResolvedValue({
      ok: true,
      status: 200,
      json: async () => ({ ok: true }),
    });
    vi.stubGlobal('fetch', fetchMock);
    const activeCtrl = new AbortController();
    vi.spyOn(nodeRegistry, 'getActiveAbortSignal').mockReturnValue(activeCtrl.signal);
    const nativeCaller = new AbortController();
    await apiPost('/api/v1/test', { a: 0 }, { signal: nativeCaller.signal });
    const nativeCombined = fetchMock.mock.calls[0][1].signal as AbortSignal;
    expect(nativeCombined.aborted).toBe(false);
    nativeCaller.abort();
    expect(nativeCombined.aborted).toBe(true);

    const origAny = (AbortSignal as unknown as { any?: unknown }).any;
    Object.defineProperty(AbortSignal, 'any', { configurable: true, value: undefined });
    try {
      const caller1 = new AbortController();
      await apiPost('/api/v1/test', { a: 1 }, { signal: caller1.signal });
      const combined1 = fetchMock.mock.calls[1][1].signal as AbortSignal;
      expect(combined1.aborted).toBe(false);
      caller1.abort();
      expect(combined1.aborted).toBe(true);

      const caller2 = new AbortController();
      caller2.abort();
      await apiPost('/api/v1/test', { a: 2 }, { signal: caller2.signal });
      const combined2 = fetchMock.mock.calls[2][1].signal as AbortSignal;
      expect(combined2.aborted).toBe(true);
    } finally {
      Object.defineProperty(AbortSignal, 'any', { configurable: true, value: origAny });
    }
  });

  it('coalesces concurrent ensureLocalSessionToken calls and resets on error', async () => {
    let resolveFetch!: (val: unknown) => void;
    const fetchMock = vi.fn().mockImplementation(
      () => new Promise((res) => { resolveFetch = res; }),
    );
    vi.stubGlobal('fetch', fetchMock);
    const p1 = ensureLocalSessionToken();
    const p2 = ensureLocalSessionToken();
    expect(fetchMock).toHaveBeenCalledTimes(1);
    resolveFetch({ ok: true, status: 200 });
    expect(await Promise.all([p1, p2])).toEqual([true, true]);

    fetchMock.mockRejectedValueOnce(new Error('network down'));
    expect(await ensureLocalSessionToken()).toBe(false);
  });
});
