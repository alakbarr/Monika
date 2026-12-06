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
  setStoredToken,
  setTokenStorageType,
  type TokenStorageType,
} from '../apiClient';

describe('apiClient token storage and HTTP helpers', () => {
  beforeEach(() => {
    vi.restoreAllMocks();
    vi.unstubAllGlobals();
    setTokenStorageType('session');
    clearStoredToken();
    sessionStorage.clear();
    localStorage.clear();
  });

  afterEach(() => {
    vi.unstubAllGlobals();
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
});
