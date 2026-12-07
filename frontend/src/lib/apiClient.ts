const BASE = '/api/v1';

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

let inMemoryToken: string | null = null;
let preferredStorage: TokenStorageType = 'session';

function notifyTokenChanged(hasToken: boolean) {
  window.dispatchEvent(new CustomEvent(AUTH_TOKEN_CHANGED_EVENT, { detail: { hasToken } }));
}

export function setTokenStorageType(type: TokenStorageType) {
  preferredStorage = type;
}

export function getStoredToken(): string {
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

export function setStoredToken(token: string, storageType: TokenStorageType = preferredStorage) {
  inMemoryToken = token;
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

export function clearStoredToken() {
  inMemoryToken = null;
  if (typeof window === 'undefined') return;
  try {
    sessionStorage.removeItem('dashboard_api_key');
    localStorage.removeItem('dashboard_api_key');
  } catch {
    // Storage access blocked
  }
  notifyTokenChanged(false);
}

export function getHeaders(): HeadersInit {
  const headers: Record<string, string> = { 'Content-Type': 'application/json' };
  const apiKey = getStoredToken();
  if (apiKey) headers['X-API-Key'] = apiKey;
  return headers;
}

function notifyAuthErrorIfNeeded(status: number) {
  if (status === 401 && typeof window !== 'undefined') {
    window.dispatchEvent(new CustomEvent('dashboard-auth-error', { detail: { status } }));
  }
}

export async function apiGet<T>(endpoint: string): Promise<T> {
  const res = await fetch(`${BASE}${endpoint}`, { headers: getHeaders(), credentials: 'same-origin' });
  notifyAuthErrorIfNeeded(res.status);
  if (!res.ok) throw new ApiError(`API ${endpoint}: ${res.status}`, res.status);
  return res.json() as Promise<T>;
}

export async function apiGetText(endpoint: string): Promise<string> {
  const res = await fetch(`${BASE}${endpoint}`, { headers: getHeaders(), credentials: 'same-origin' });
  notifyAuthErrorIfNeeded(res.status);
  if (!res.ok) throw new ApiError(`API ${endpoint}: ${res.status}`, res.status);
  return res.text();
}

async function apiRequest<T>(
  method: 'POST' | 'PUT' | 'PATCH' | 'DELETE',
  endpoint: string,
  body?: unknown,
): Promise<T> {
  const init: RequestInit = {
    method,
    headers: getHeaders(),
    credentials: 'same-origin',
  };
  if (body !== undefined) {
    init.body = JSON.stringify(body);
  }
  const res = await fetch(`${BASE}${endpoint}`, init);
  notifyAuthErrorIfNeeded(res.status);
  if (!res.ok) {
    const errData = (await res.json().catch(() => ({}))) as { detail?: string; message?: string } & Record<string, unknown>;
    throw new ApiError(errData.detail || errData.message || `API ${method} ${endpoint}: ${res.status}`, res.status, errData);
  }
  return res.json() as Promise<T>;
}

export const apiPost = <T>(endpoint: string, body?: unknown): Promise<T> =>
  apiRequest<T>('POST', endpoint, body);

export const apiPut = <T>(endpoint: string, body?: unknown): Promise<T> =>
  apiRequest<T>('PUT', endpoint, body);

export const apiPatch = <T>(endpoint: string, body?: unknown): Promise<T> =>
  apiRequest<T>('PATCH', endpoint, body);

export const apiDel = <T>(endpoint: string): Promise<T> => apiRequest<T>('DELETE', endpoint);

export async function apiPostForm<T>(endpoint: string, formData: FormData): Promise<T> {
  const headers: Record<string, string> = {};
  const apiKey = getStoredToken();
  if (apiKey) headers['X-API-Key'] = apiKey;
  const res = await fetch(`${BASE}${endpoint}`, {
    method: 'POST',
    headers,
    body: formData,
    credentials: 'same-origin',
  });
  notifyAuthErrorIfNeeded(res.status);
  if (!res.ok) {
    const errData = (await res.json().catch(() => ({}))) as { detail?: string; message?: string };
    throw new ApiError(errData.detail || errData.message || `API POST ${endpoint}: ${res.status}`, res.status);
  }
  return res.json() as Promise<T>;
}

export async function ensureLocalSessionToken(): Promise<boolean> {
  if (getStoredToken()) return true;
  try {
    const res = await fetch(`${BASE}/auth/local-session`, { method: 'POST', credentials: 'same-origin' });
    return res.ok;
  } catch {
    return false;
  }
}
