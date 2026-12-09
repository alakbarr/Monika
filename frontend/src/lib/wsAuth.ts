import { api } from './api';
import { ensureLocalSessionToken, getStoredToken, isAuthStatusError } from './apiClient';

export type WsConnectPlan =
  | { kind: 'connect'; authQueryParam: string; hasTicket: boolean; inBandToken: string }
  | { kind: 'pause_auth' }
  | { kind: 'retry_backoff' };

/**
 * Resolve how a Dashboard WebSocket hook should authenticate before opening a socket.
 * Never permits opening an unauthenticated socket without a ticket or stored API key.
 */
export async function resolveWsConnectPlan(): Promise<WsConnectPlan> {
  if (!getStoredToken()) {
    try {
      const status = await api.authStatus();
      if (!status.authenticated) {
        if (status.is_localhost && !status.auth_required) {
          const bootstrapped = await ensureLocalSessionToken();
          if (!bootstrapped) {
            return { kind: 'retry_backoff' };
          }
        } else {
          return { kind: 'pause_auth' };
        }
      }
    } catch (err) {
      if (isAuthStatusError(err)) {
        return { kind: 'pause_auth' };
      }
    }
  }

  try {
    const ticketRes = await api.createWsTicket();
    if (ticketRes?.ticket) {
      return {
        kind: 'connect',
        authQueryParam: `ticket=${encodeURIComponent(ticketRes.ticket)}`,
        hasTicket: true,
        inBandToken: '',
      };
    }
  } catch (err) {
    if (isAuthStatusError(err)) {
      return { kind: 'pause_auth' };
    }
  }

  const storedToken = getStoredToken();
  if (storedToken) {
    return { kind: 'connect', authQueryParam: '', hasTicket: false, inBandToken: storedToken };
  }
  return { kind: 'retry_backoff' };
}

export function computeWsReconnectDelay(code: number, attempts: number): number {
  const baseDelay =
    code === 1008 ? 15000 : Math.min(30000, 1000 * Math.pow(1.5, Math.min(attempts, 8)));
  return Math.round(baseDelay + Math.random() * 800);
}

export function cleanupWebSocket(sock: WebSocket | null): void {
  if (!sock) return;
  try {
    sock.onopen = null;
    sock.onclose = null;
    sock.onerror = null;
    sock.onmessage = null;
    sock.close();
  } catch {
    // ignore
  }
}
