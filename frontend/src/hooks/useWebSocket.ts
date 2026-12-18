import { useEffect, useRef, useCallback } from 'react';
import { useDashboardStore } from '../store/dashboardStore';
import { AUTH_TOKEN_CHANGED_EVENT } from '../lib/api';
import { getNativeBridge, openNativeAwareWebSocket } from '../lib/nativeBridge';
import { NODE_CHANGED_EVENT, nodeRegistry } from '../lib/nodeRegistry';
import { cleanupWebSocket, computeWsReconnectDelay, resolveWsConnectPlan } from '../lib/wsAuth';

interface LiveEvent {
  type:
    | 'tick'
    | 'cycle_triggered'
    | 'position_closed'
    | 'trade_approved'
    | 'risk_override_updated'
    | 'order_state_change'
    | 'connection_established'
    | 'open_approvals'
    | string;
  payload?: Record<string, unknown>;
  timestamp?: string;
  seq?: number;
  as_of_seq?: number;
  requests?: Array<Record<string, unknown>>;
}

export const useWebSocket = () => {
  const ws = useRef<WebSocket | null>(null);
  const reconnectTimer = useRef<ReturnType<typeof setTimeout> | undefined>(undefined);
  const reconnectAttempts = useRef<number>(0);
  const pingTimer = useRef<ReturnType<typeof setInterval> | undefined>(undefined);
  const lastSeq = useRef<number>(0);
  const isMounted = useRef<boolean>(false);
  const connectGen = useRef<number>(0);
  const isAuthenticatedRef = useRef<boolean>(false);

  const connect = useCallback(async () => {
    if (typeof window === 'undefined') return;
    const gen = ++connectGen.current;

    clearTimeout(reconnectTimer.current);
    if (pingTimer.current) clearInterval(pingTimer.current);
    cleanupWebSocket(ws.current);
    ws.current = null;
    isAuthenticatedRef.current = false;

    if (nodeRegistry.isZeroNodeIdle() || nodeRegistry.isAwaitingNativeBootstrap()) {
      useDashboardStore.getState().setWsConnected(false);
      return;
    }

    const plan = await resolveWsConnectPlan();
    if (!isMounted.current || gen !== connectGen.current) return;

    if (plan.kind === 'pause_auth') {
      useDashboardStore.getState().setWsConnected(false);
      return;
    }

    if (plan.kind === 'retry_backoff') {
      useDashboardStore.getState().setWsConnected(false);
      reconnectAttempts.current += 1;
      const delay = computeWsReconnectDelay(1006, reconnectAttempts.current);
      reconnectTimer.current = setTimeout(() => {
        void connect();
      }, delay);
      return;
    }

    const queryParts: string[] = [];
    if (lastSeq.current > 0) queryParts.push(`since_seq=${lastSeq.current}`);
    if (plan.authQueryParam) queryParts.push(plan.authQueryParam);
    const queryString = queryParts.length > 0 ? `?${queryParts.join('&')}` : '';
    const url = nodeRegistry.getActiveWsUrl('/ws/live-feed', queryString);

    try {
      const socket = openNativeAwareWebSocket(url, nodeRegistry.getActiveNode()?.certPinSha256);

      socket.onopen = () => {
        if (!isMounted.current || gen !== connectGen.current) {
          cleanupWebSocket(socket);
          return;
        }

        if (plan.hasTicket) {
          isAuthenticatedRef.current = true;
          useDashboardStore.getState().setWsConnected(true);
        } else if (socket.readyState === WebSocket.OPEN) {
          socket.send(JSON.stringify({ type: 'authenticate', token: plan.inBandToken }));
        }

        // Keep-alive heartbeat ping every 25 seconds
        if (pingTimer.current) clearInterval(pingTimer.current);
        pingTimer.current = setInterval(() => {
          if (socket.readyState === WebSocket.OPEN) {
            socket.send('ping');
          }
        }, 25_000);
      };

      socket.onmessage = (e) => {
        if (!isMounted.current || gen !== connectGen.current) return;
        try {
          if (e.data === 'pong') return;

          const event: LiveEvent = JSON.parse(e.data);
          const state = useDashboardStore.getState();

          if (!isAuthenticatedRef.current) {
            isAuthenticatedRef.current = true;
            reconnectAttempts.current = 0;
            state.setWsConnected(true);
          }

          if (event.seq != null) {
            lastSeq.current = Math.max(lastSeq.current, event.seq);
          } else if (event.as_of_seq != null) {
            lastSeq.current = Math.max(lastSeq.current, event.as_of_seq);
          }

          switch (event.type) {
            case 'connection_established':
              reconnectAttempts.current = 0;
              break;
            case 'open_approvals':
              state.fetchQuick();
              break;
            case 'tick':
              if (event.payload) {
                state.updateTickPrice(event.payload);
              }
              break;
            case 'cycle_triggered':
            case 'position_closed':
            case 'order_state_change':
            case 'manual_order_submitted':
              state.fetchQuick();
              break;
            case 'risk_override_updated':
            case 'config_updated':
            case 'model_catalog_updated':
            case 'model_discovery_synced':
              state.fetchAll();
              window.dispatchEvent(new CustomEvent('monika:catalog-updated', { detail: event }));
              break;
            case 'kill_switch_activated':
            case 'circuit_breaker':
            case 'risk_breach':
              if (event.payload) {
                state.addActivity(event.payload);
              }
              {
                const bridge = getNativeBridge();
                if (bridge.getPlatform() === 'tauri-android' && bridge.sendLocalNotification) {
                  void bridge.sendLocalNotification({
                    channelId: 'monika_critical_alerts',
                    title: 'Monika Critical Risk Alert',
                    body: `Event: ${event.type.replace(/_/g, ' ')}`,
                  });
                }
              }
              state.fetchAll();
              break;
            case 'approval_requested':
            case 'approval_resolved':
            case 'trade_approved':
            case 'steer_injected':
              if (event.payload) {
                state.addActivity(event.payload);
              }
              if (event.type === 'approval_requested') {
                const bridge = getNativeBridge();
                if (bridge.getPlatform() === 'tauri-android' && bridge.sendLocalNotification) {
                  void bridge.sendLocalNotification({
                    channelId: 'monika_hitl_approvals',
                    title: 'Monika Trade Approval Pending',
                    body: 'Open Positions tab to review and confirm with biometrics.',
                  });
                }
              }
              state.fetchQuick();
              break;
            case 'analysis_cycle_start':
            case 'analysis_step_start':
              if (event.payload) {
                state.addActivity(event.payload);
              }
              state.fetchQuick();
              break;
            case 'analysis_step_complete':
            case 'analysis_cycle_complete':
              if (event.payload) {
                state.addActivity(event.payload);
              }
              state.fetchQuick();
              break;
            case 'agent_room_event':
            case 'agent_interrupt':
            case 'orchestration_update':
              window.dispatchEvent(new CustomEvent('monika:agent-room-event', { detail: event }));
              break;
            default:
              break;
          }
        } catch {
          // ignore non-JSON or malformed messages
        }
      };

      socket.onclose = (ev) => {
        if (pingTimer.current) clearInterval(pingTimer.current);
        if (!isMounted.current || gen !== connectGen.current) return;
        isAuthenticatedRef.current = false;
        useDashboardStore.getState().setWsConnected(false);

        reconnectAttempts.current += 1;
        if (ev.code === 1008 && reconnectAttempts.current >= 5) {
          return;
        }
        const delay = computeWsReconnectDelay(ev.code, reconnectAttempts.current);
        clearTimeout(reconnectTimer.current);
        reconnectTimer.current = setTimeout(() => {
          const probe =
            ev.code !== 1008 ? nodeRegistry.probeAndFailoverActiveNode() : Promise.resolve(null);
          void probe.finally(() => {
            if (isMounted.current && gen === connectGen.current) {
              void connect();
            }
          });
        }, delay);
      };

      socket.onerror = () => {
        if (!isMounted.current || gen !== connectGen.current) return;
        useDashboardStore.getState().setWsConnected(false);
        try {
          socket.close();
        } catch {
          // ignore
        }
      };

      ws.current = socket;
    } catch {
      useDashboardStore.getState().setWsConnected(false);
      reconnectAttempts.current += 1;
      const delay = Math.min(30000, 2000 * Math.pow(1.5, Math.min(reconnectAttempts.current, 6)));
      clearTimeout(reconnectTimer.current);
      reconnectTimer.current = setTimeout(() => {
        void connect();
      }, Math.round(delay));
    }
  }, []);

  useEffect(() => {
    isMounted.current = true;
    void connect();

    const handleAuthTokenChanged = (ev: Event) => {
      const hasToken = Boolean((ev as CustomEvent<{ hasToken?: boolean }>).detail?.hasToken);
      if (hasToken) {
        reconnectAttempts.current = 0;
        void connect();
      } else {
        connectGen.current += 1;
        clearTimeout(reconnectTimer.current);
        if (pingTimer.current) clearInterval(pingTimer.current);
        cleanupWebSocket(ws.current);
        ws.current = null;
        isAuthenticatedRef.current = false;
        useDashboardStore.getState().setWsConnected(false);
      }
    };

    const handleNodeChanged = () => {
      connectGen.current += 1;
      clearTimeout(reconnectTimer.current);
      if (pingTimer.current) clearInterval(pingTimer.current);
      cleanupWebSocket(ws.current);
      ws.current = null;
      isAuthenticatedRef.current = false;
      lastSeq.current = 0;
      reconnectAttempts.current = 0;
      useDashboardStore.getState().setWsConnected(false);
      if (!nodeRegistry.isZeroNodeIdle() && !nodeRegistry.isAwaitingNativeBootstrap()) {
        void connect();
      }
    };

    window.addEventListener(AUTH_TOKEN_CHANGED_EVENT, handleAuthTokenChanged);
    window.addEventListener(NODE_CHANGED_EVENT, handleNodeChanged);
    return () => {
      isMounted.current = false;
      connectGen.current += 1;
      window.removeEventListener(AUTH_TOKEN_CHANGED_EVENT, handleAuthTokenChanged);
      window.removeEventListener(NODE_CHANGED_EVENT, handleNodeChanged);
      clearTimeout(reconnectTimer.current);
      if (pingTimer.current) clearInterval(pingTimer.current);
      cleanupWebSocket(ws.current);
      ws.current = null;
      useDashboardStore.getState().setWsConnected(false);
    };
  }, [connect]);

  return ws;
};
