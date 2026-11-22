const BASE = '/api/v1';

export type TokenStorageType = 'session' | 'memory';

let inMemoryToken: string | null = null;
let preferredStorage: TokenStorageType = 'session';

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
}

export function getHeaders(): HeadersInit {
  const headers: Record<string, string> = { 'Content-Type': 'application/json' };
  const apiKey = getStoredToken();
  if (apiKey) headers['X-API-Key'] = apiKey;
  return headers;
}

function notifyAuthErrorIfNeeded(status: number) {
  if ((status === 401 || status === 403) && typeof window !== 'undefined') {
    window.dispatchEvent(new CustomEvent('dashboard-auth-error', { detail: { status } }));
  }
}

export async function apiGet<T>(endpoint: string): Promise<T> {
  const res = await fetch(`${BASE}${endpoint}`, { headers: getHeaders(), credentials: 'same-origin' });
  notifyAuthErrorIfNeeded(res.status);
  if (!res.ok) throw new Error(`API ${endpoint}: ${res.status}`);
  return res.json() as Promise<T>;
}

export async function apiPost<T>(endpoint: string, body?: unknown): Promise<T> {
  const res = await fetch(`${BASE}${endpoint}`, {
    method: 'POST',
    headers: getHeaders(),
    credentials: 'same-origin',
    body: body !== undefined ? JSON.stringify(body) : undefined,
  });
  notifyAuthErrorIfNeeded(res.status);
  if (!res.ok) {
    const errData = (await res.json().catch(() => ({}))) as { detail?: string; message?: string };
    throw new Error(errData.detail || errData.message || `API POST ${endpoint}: ${res.status}`);
  }
  return res.json() as Promise<T>;
}

export async function apiPut<T>(endpoint: string, body?: unknown): Promise<T> {
  const res = await fetch(`${BASE}${endpoint}`, {
    method: 'PUT',
    headers: getHeaders(),
    credentials: 'same-origin',
    body: body !== undefined ? JSON.stringify(body) : undefined,
  });
  notifyAuthErrorIfNeeded(res.status);
  if (!res.ok) {
    const errData = (await res.json().catch(() => ({}))) as { detail?: string; message?: string };
    throw new Error(errData.detail || errData.message || `API PUT ${endpoint}: ${res.status}`);
  }
  return res.json() as Promise<T>;
}

export async function apiDel<T>(endpoint: string): Promise<T> {
  const res = await fetch(`${BASE}${endpoint}`, { method: 'DELETE', headers: getHeaders(), credentials: 'same-origin' });
  notifyAuthErrorIfNeeded(res.status);
  if (!res.ok) {
    const errData = (await res.json().catch(() => ({}))) as { detail?: string; message?: string };
    throw new Error(errData.detail || errData.message || `API DELETE ${endpoint}: ${res.status}`);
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
