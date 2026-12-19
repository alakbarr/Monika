import { getNativeBridge, shouldUseNativeTransport } from './nativeBridge';
import { NODE_MISMATCH_EVENT, nodeRegistry, normalizeNodeEndpoint } from './nodeRegistry';

export type TokenStorageType = 'session' | 'memory';

export const AUTH_TOKEN_CHANGED_EVENT = 'monika:auth-token-changed';

export class ApiError extends Error {
  readonly status: number;
  readonly details?: Record<string, unknown>;

  constructor(message: string, status: number, details?: Record<string, unknown>) {
    super(message);
    this.name = 'ApiError';
    this.status = status;
    this.details = details;
  }
}

export function isAuthStatusError(err: unknown): boolean {
  return err instanceof ApiError && (err.status === 401 || err.status === 403);
}

export interface RequestHeaderOptions {
  isMutation?: boolean;
  endpoint?: string;
  omitContentType?: boolean;
}

export interface DirectNodeRequestOptions {
  method?: 'GET' | 'POST' | 'PUT' | 'PATCH' | 'DELETE';
  body?: unknown;
  token?: string;
  targetNodeId?: string;
  certPinSha256?: string;
  signal?: AbortSignal;
}

let inMemoryToken: string | null = null;
let preferredStorage: TokenStorageType = 'session';

function notifyTokenChanged(hasToken: boolean): void {
  if (typeof window !== 'undefined') {
    window.dispatchEvent(new CustomEvent(AUTH_TOKEN_CHANGED_EVENT, { detail: { hasToken } }));
  }
}

nodeRegistry.registerTokenSyncHandler((nextToken) => {
  inMemoryToken = nextToken;
  notifyTokenChanged(Boolean(nextToken));
});

export function setTokenStorageType(type: TokenStorageType): void {
  preferredStorage = type;
}

export function getStoredToken(): string {
  const activeNode = nodeRegistry.getActiveNode();
  if (activeNode) {
    return inMemoryToken || nodeRegistry.getCachedNodeToken(activeNode.nodeId) || '';
  }
  if (typeof window === 'undefined') return inMemoryToken || '';
  if (inMemoryToken) return inMemoryToken;
  try {
    localStorage.removeItem('dashboard_api_key');
    const sessionVal = sessionStorage.getItem('dashboard_api_key');
    if (sessionVal) return sessionVal;
  } catch {
    // Storage access blocked or unavailable
  }
  return '';
}

export function setStoredToken(token: string, storageType: TokenStorageType = preferredStorage): void {
  inMemoryToken = token;
  const activeNode = nodeRegistry.getActiveNode();
  if (activeNode) {
    void nodeRegistry.setNodeToken(activeNode.nodeId, token);
    notifyTokenChanged(Boolean(token));
    return;
  }
  if (typeof window === 'undefined') return;
  try {
    localStorage.removeItem('dashboard_api_key');
    if (storageType === 'session') {
      sessionStorage.setItem('dashboard_api_key', token);
    } else if (storageType === 'memory') {
      sessionStorage.removeItem('dashboard_api_key');
    }
  } catch {
    // Storage access blocked
  }
  notifyTokenChanged(Boolean(token));
}

export function clearStoredToken(): void {
  inMemoryToken = null;
  const activeNode = nodeRegistry.getActiveNode();
  if (activeNode) {
    void nodeRegistry.setNodeToken(activeNode.nodeId, '');
    notifyTokenChanged(false);
    return;
  }
  if (typeof window === 'undefined') return;
  try {
    sessionStorage.removeItem('dashboard_api_key');
    localStorage.removeItem('dashboard_api_key');
  } catch {
    // Storage access blocked
  }
  notifyTokenChanged(false);
}

function shouldAttachTargetNodeHeader(options?: RequestHeaderOptions): boolean {
  if (!options?.isMutation) return false;
  const endpoint = (options.endpoint || '').trim();
  if (endpoint.startsWith('/auth/') || endpoint === '/remote/pair/exchange') {
    return false;
  }
  return true;
}

export function getHeaders(options?: RequestHeaderOptions): HeadersInit {
  const headers: Record<string, string> = {};
  if (!options?.omitContentType) {
    headers['Content-Type'] = 'application/json';
  }
  const token = getStoredToken();
  const activeNode = nodeRegistry.getActiveNode();
  if (token) {
    if (token.startsWith('mkd_') || activeNode?.authKind === 'device_token') {
      headers['X-Device-Token'] = token;
    } else {
      headers['X-API-Key'] = token;
    }
  }
  if (shouldAttachTargetNodeHeader(options)) {
    const targetNodeId = nodeRegistry.getActiveNodeId();
    if (targetNodeId) {
      headers['X-Monika-Target-Node-Id'] = targetNodeId;
    }
  }
  return headers;
}

function notifyAuthErrorIfNeeded(status: number): void {
  if (status === 401 && typeof window !== 'undefined') {
    window.dispatchEvent(new CustomEvent('dashboard-auth-error', { detail: { status } }));
  }
}

function notifyNodeMismatchIfNeeded(status: number, detail?: string): void {
  if (
    status === 409 &&
    typeof window !== 'undefined' &&
    detail &&
    detail.toLowerCase().includes('target node mismatch')
  ) {
    window.dispatchEvent(new CustomEvent(NODE_MISMATCH_EVENT, { detail: { status, detail } }));
  }
}

function resolveApiUrl(endpoint: string): string {
  const base = nodeRegistry.getActiveBaseUrl();
  const normalizedEndpoint = endpoint.startsWith('/') ? endpoint : `/${endpoint}`;
  return `${base}${normalizedEndpoint}`;
}

function resolveCredentialsMode(url: string): RequestCredentials {
  return url.startsWith('/') ? 'same-origin' : 'omit';
}

function combineAbortSignals(a?: AbortSignal, b?: AbortSignal): AbortSignal | undefined {
  if (!a) return b;
  if (!b) return a;
  if (typeof AbortSignal !== 'undefined' && typeof AbortSignal.any === 'function') {
    return AbortSignal.any([a, b]);
  }
  const ctrl = new AbortController();
  const abort = () => ctrl.abort();
  if (a.aborted || b.aborted) {
    ctrl.abort();
    return ctrl.signal;
  }
  a.addEventListener('abort', abort, { once: true });
  b.addEventListener('abort', abort, { once: true });
  return ctrl.signal;
}

async function performFetch(
  url: string,
  init: RequestInit,
  opts?: { certPinSha256?: string; attachActiveSignal?: boolean },
): Promise<Response> {
  const certPinSha256 =
    opts && 'certPinSha256' in opts ? opts.certPinSha256 : nodeRegistry.getActiveNode()?.certPinSha256;
  const bridge = getNativeBridge();
  const activeSignal = opts?.attachActiveSignal === false ? undefined : nodeRegistry.getActiveAbortSignal();
  const resolvedSignal = combineAbortSignals(init.signal ?? undefined, activeSignal);
  const finalInit: RequestInit =
    resolvedSignal !== undefined ? { ...init, signal: resolvedSignal } : { ...init };

  if (bridge.getPlatform() !== 'web' && shouldUseNativeTransport(url, certPinSha256)) {
    return bridge.pinnedFetch(url, {
      ...finalInit,
      certPinSha256,
    });
  }
  return fetch(url, finalInit);
}

export async function apiGet<T>(endpoint: string): Promise<T> {
  const url = resolveApiUrl(endpoint);
  const res = await performFetch(url, {
    headers: getHeaders(),
    credentials: resolveCredentialsMode(url),
  });
  notifyAuthErrorIfNeeded(res.status);
  if (!res.ok) throw new ApiError(`API ${endpoint}: ${res.status}`, res.status);
  return res.json() as Promise<T>;
}

export async function apiGetText(endpoint: string): Promise<string> {
  const url = resolveApiUrl(endpoint);
  const res = await performFetch(url, {
    headers: getHeaders(),
    credentials: resolveCredentialsMode(url),
  });
  notifyAuthErrorIfNeeded(res.status);
  if (!res.ok) throw new ApiError(`API ${endpoint}: ${res.status}`, res.status);
  return res.text();
}

async function apiRequest<T>(
  method: 'POST' | 'PUT' | 'PATCH' | 'DELETE',
  endpoint: string,
  body?: unknown,
  options?: { signal?: AbortSignal },
): Promise<T> {
  const url = resolveApiUrl(endpoint);
  const init: RequestInit = {
    method,
    headers: getHeaders({ isMutation: true, endpoint }),
    credentials: resolveCredentialsMode(url),
    ...(options?.signal ? { signal: options.signal } : {}),
  };
  if (body !== undefined) {
    init.body = JSON.stringify(body);
  }
  const res = await performFetch(url, init);
  notifyAuthErrorIfNeeded(res.status);
  if (!res.ok) {
    const errData = (await res.json().catch(() => ({}))) as { detail?: string; message?: string } & Record<string, unknown>;
    notifyNodeMismatchIfNeeded(res.status, errData.detail);
    throw new ApiError(errData.detail || errData.message || `API ${method} ${endpoint}: ${res.status}`, res.status, errData);
  }
  return res.json() as Promise<T>;
}

export const apiPost = <T>(endpoint: string, body?: unknown, options?: { signal?: AbortSignal }): Promise<T> =>
  apiRequest<T>('POST', endpoint, body, options);

export const apiPut = <T>(endpoint: string, body?: unknown): Promise<T> =>
  apiRequest<T>('PUT', endpoint, body);

export const apiPatch = <T>(endpoint: string, body?: unknown): Promise<T> =>
  apiRequest<T>('PATCH', endpoint, body);

export const apiDel = <T>(endpoint: string): Promise<T> => apiRequest<T>('DELETE', endpoint);

export async function apiPostForm<T>(endpoint: string, formData: FormData): Promise<T> {
  const url = resolveApiUrl(endpoint);
  const headers = getHeaders({ isMutation: true, endpoint, omitContentType: true });
  const res = await performFetch(url, {
    method: 'POST',
    headers,
    body: formData,
    credentials: resolveCredentialsMode(url),
  });
  notifyAuthErrorIfNeeded(res.status);
  if (!res.ok) {
    const errData = (await res.json().catch(() => ({}))) as { detail?: string; message?: string };
    notifyNodeMismatchIfNeeded(res.status, errData.detail);
    throw new ApiError(errData.detail || errData.message || `API POST ${endpoint}: ${res.status}`, res.status);
  }
  return res.json() as Promise<T>;
}

let inFlightLocalSession: Promise<boolean> | null = null;

export async function ensureLocalSessionToken(): Promise<boolean> {
  if (getStoredToken()) return true;
  if (nodeRegistry.isZeroNodeIdle()) return false;
  const activeNode = nodeRegistry.getActiveNode();
  if (activeNode && (activeNode.mode === 'vps' || activeNode.authKind === 'device_token')) {
    return false;
  }
  if (inFlightLocalSession) return inFlightLocalSession;

  const url = resolveApiUrl('/auth/local-session');
  const init: RequestInit = {
    method: 'POST',
    credentials: resolveCredentialsMode(url),
  };
  if (nodeRegistry.getNodes().length > 0 || nodeRegistry.getSwitchGeneration() > 0) {
    init.signal = nodeRegistry.getActiveAbortSignal();
  }

  inFlightLocalSession = performFetch(url, init, { attachActiveSignal: false })
    .then((res) => res.ok)
    .catch(() => false)
    .finally(() => {
      inFlightLocalSession = null;
    });
  return inFlightLocalSession;
}

export async function requestNodeDirect<T>(
  baseUrl: string,
  endpoint: string,
  options: DirectNodeRequestOptions = {},
): Promise<T> {
  const cleanBase = normalizeNodeEndpoint(baseUrl);
  const normalizedEndpoint = endpoint.startsWith('/') ? endpoint : `/${endpoint}`;
  const url = `${cleanBase}/api/v1${normalizedEndpoint}`;
  const method = options.method ?? 'GET';
  const headers: Record<string, string> = { 'Content-Type': 'application/json' };
  const token = options.token?.trim();
  if (token) {
    if (token.startsWith('mkd_')) {
      headers['X-Device-Token'] = token;
    } else {
      headers['X-API-Key'] = token;
    }
  }
  if (
    method !== 'GET' &&
    options.targetNodeId &&
    !normalizedEndpoint.startsWith('/auth/') &&
    normalizedEndpoint !== '/remote/pair/exchange'
  ) {
    headers['X-Monika-Target-Node-Id'] = options.targetNodeId;
  }

  const init: RequestInit = {
    method,
    headers,
    credentials: 'omit',
    signal: options.signal,
  };
  if (options.body !== undefined && method !== 'GET') {
    init.body = JSON.stringify(options.body);
  }

  const res = await performFetch(url, init, {
    certPinSha256: options.certPinSha256,
    attachActiveSignal: false,
  });

  if (!res.ok) {
    const errData = (await res.json().catch(() => ({}))) as { detail?: string; message?: string } & Record<string, unknown>;
    throw new ApiError(
      errData.detail || errData.message || `API ${method} ${normalizedEndpoint}: ${res.status}`,
      res.status,
      errData,
    );
  }
  return res.json() as Promise<T>;
}
