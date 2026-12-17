// ==============================================================================
// File: src/hooks/useAgentChatWs.ts
// Description: Custom hook encapsulating Agent Chat WebSocket connection & lifecycle
// ==============================================================================

import { useState, useRef, useEffect, useCallback } from 'react';
import { AUTH_TOKEN_CHANGED_EVENT, api } from '../lib/api';
import { openNativeAwareWebSocket } from '../lib/nativeBridge';
import { NODE_CHANGED_EVENT, nodeRegistry } from '../lib/nodeRegistry';
import { cleanupWebSocket, computeWsReconnectDelay, resolveWsConnectPlan } from '../lib/wsAuth';
import { useDashboardStore } from '../store/dashboardStore';
import type { UploadRefResponse } from '../types/openapi';
import type { ChatMessage, ChatToolEvent, ChatProposedAction } from '../types/ui';

let fallbackMessageSeq = 0;

const newMessageId = (): string => {
  if (typeof crypto !== 'undefined' && typeof crypto.randomUUID === 'function') {
    return crypto.randomUUID();
  }
  if (typeof crypto !== 'undefined' && typeof crypto.getRandomValues === 'function') {
    const bytes = new Uint8Array(8);
    crypto.getRandomValues(bytes);
    const hex = Array.from(bytes, (b) => b.toString(16).padStart(2, '0')).join('');
    return `msg-${Date.now()}-${hex}`;
  }
  fallbackMessageSeq += 1;
  return `msg-${Date.now()}-${fallbackMessageSeq}`;
};

const SESSION_STORAGE_KEY = 'monika.agentChat.sessionId';
export const RESUME_CHAT_SESSION_EVENT = 'monika:resume-chat-session';

export function requestResumeChatSession(sessionId: string): void {
  writeStoredSessionId(sessionId);
  if (typeof window !== 'undefined') {
    window.dispatchEvent(new CustomEvent(RESUME_CHAT_SESSION_EVENT, { detail: { sessionId } }));
  }
}

const readStoredSessionId = (): string | null => {
  try {
    return window.sessionStorage.getItem(SESSION_STORAGE_KEY);
  } catch {
    return null;
  }
};

const writeStoredSessionId = (sid: string | null): void => {
  try {
    if (sid) {
      window.sessionStorage.setItem(SESSION_STORAGE_KEY, sid);
    } else {
      window.sessionStorage.removeItem(SESSION_STORAGE_KEY);
    }
  } catch {
    // ignore restricted storage
  }
};

export function useAgentChatWs() {
  const [messages, setMessages] = useState<ChatMessage[]>([]);
  const [wsConnected, setWsConnected] = useState<boolean>(false);
  const [isProcessing, setIsProcessing] = useState<boolean>(false);
  const [activeToolEvents, setActiveToolEvents] = useState<ChatToolEvent[]>([]);
  const [tierModels, setTierModels] = useState<Record<string, string>>({});
  const [sessionId, setSessionId] = useState<string | null>(() => readStoredSessionId());

  const socketRef = useRef<WebSocket | null>(null);
  const sessionIdRef = useRef<string | null>(sessionId);
  const hydratedSessionRef = useRef<string | null>(null);
  const lastSeqRef = useRef<number>(0);
  const isMountedRef = useRef<boolean>(true);
  const connectGenRef = useRef<number>(0);
  const isAuthenticatedRef = useRef<boolean>(false);
  const reconnectAttemptsRef = useRef<number>(0);
  const reconnectTimerRef = useRef<ReturnType<typeof setTimeout> | undefined>(undefined);
  const pingTimerRef = useRef<ReturnType<typeof setInterval> | undefined>(undefined);

  const connect = useCallback(async () => {
    const gen = ++connectGenRef.current;
    clearTimeout(reconnectTimerRef.current);
    if (pingTimerRef.current) clearInterval(pingTimerRef.current);
    cleanupWebSocket(socketRef.current);
    socketRef.current = null;
    isAuthenticatedRef.current = false;

    if (nodeRegistry.isZeroNodeIdle() || nodeRegistry.isAwaitingNativeBootstrap()) {
      setWsConnected(false);
      setIsProcessing(false);
      return;
    }

    const plan = await resolveWsConnectPlan();
    if (!isMountedRef.current || gen !== connectGenRef.current) return;

    if (plan.kind === 'pause_auth') {
      setWsConnected(false);
      setIsProcessing(false);
      return;
    }

    if (plan.kind === 'retry_backoff') {
      setWsConnected(false);
      setIsProcessing(false);
      reconnectAttemptsRef.current += 1;
      const delay = computeWsReconnectDelay(1006, reconnectAttemptsRef.current);
      reconnectTimerRef.current = setTimeout(() => {
        void connect();
      }, delay);
      return;
    }

    const queryParts: string[] = [];
    if (lastSeqRef.current > 0) queryParts.push(`since_seq=${lastSeqRef.current}`);
    if (sessionIdRef.current) queryParts.push(`session_id=${encodeURIComponent(sessionIdRef.current)}`);
    if (plan.authQueryParam) queryParts.push(plan.authQueryParam);
    const queryString = queryParts.length > 0 ? `?${queryParts.join('&')}` : '';
    const url = nodeRegistry.getActiveWsUrl('/ws/agent-chat', queryString);

    let ws: WebSocket;
    try {
      ws = openNativeAwareWebSocket(url, nodeRegistry.getActiveNode()?.certPinSha256);
    } catch {
      cleanupWebSocket(socketRef.current);
      socketRef.current = null;
      isAuthenticatedRef.current = false;
      setWsConnected(false);
      setIsProcessing(false);
      reconnectAttemptsRef.current += 1;
      const delay = computeWsReconnectDelay(1006, reconnectAttemptsRef.current);
      reconnectTimerRef.current = setTimeout(() => {
        void connect();
      }, delay);
      return;
    }

    ws.onopen = () => {
      if (!isMountedRef.current || gen !== connectGenRef.current) {
        ws.close();
        return;
      }

      if (plan.hasTicket) {
        isAuthenticatedRef.current = true;
        setWsConnected(true);
      } else if (ws.readyState === WebSocket.OPEN) {
        ws.send(JSON.stringify({ type: 'authenticate', token: plan.inBandToken }));
      }

      if (pingTimerRef.current) clearInterval(pingTimerRef.current);
      pingTimerRef.current = setInterval(() => {
        if (ws.readyState === WebSocket.OPEN) {
          ws.send('ping');
        }
      }, 25_000);
    };

    ws.onmessage = (event) => {
      if (!isMountedRef.current || gen !== connectGenRef.current) return;
      try {
        if (event.data === 'pong') return;
        const data = JSON.parse(event.data);
        if (!isAuthenticatedRef.current) {
          isAuthenticatedRef.current = true;
          reconnectAttemptsRef.current = 0;
          setWsConnected(true);
        }
        if (typeof data.seq === 'number') {
          lastSeqRef.current = Math.max(lastSeqRef.current, data.seq);
        }

        switch (data.type) {
          case 'connection_established':
            reconnectAttemptsRef.current = 0;
            if (data.tier_models && typeof data.tier_models === 'object') {
              setTierModels(data.tier_models);
            }
            if (typeof data.session_id === 'string' && data.session_id.trim()) {
              const resolvedSid = data.session_id.trim();
              const shouldHydrate =
                sessionIdRef.current === resolvedSid && hydratedSessionRef.current !== resolvedSid;
              sessionIdRef.current = resolvedSid;
              hydratedSessionRef.current = resolvedSid;
              setSessionId(resolvedSid);
              writeStoredSessionId(resolvedSid);
              if (shouldHydrate) {
                api
                  .sessionMessages(resolvedSid, 50)
                  .then((rows) => {
                    if (!isMountedRef.current || sessionIdRef.current !== resolvedSid) return;
                    if (Array.isArray(rows) && rows.length > 0) {
                      setMessages((prev) => {
                        if (prev.some((m) => !m.id.startsWith('appr-'))) return prev;
                        const histMsgs: ChatMessage[] = rows.map((r, idx) => ({
                          id: `hist-${resolvedSid}-${idx}`,
                          role: r.role === 'user' ? 'user' : 'assistant',
                          text: r.message,
                          timestamp: r.timestamp ?? new Date().toISOString(),
                        }));
                        return [...histMsgs, ...prev];
                      });
                    }
                  })
                  .catch(() => {});
              }
            }
            break;

          case 'config_updated':
          case 'model_catalog_updated': {
            const payload =
              data.tier_models && typeof data.tier_models === 'object'
                ? data.tier_models
                : data.data?.tier_models && typeof data.data.tier_models === 'object'
                  ? data.data.tier_models
                  : null;
            if (payload) {
              setTierModels(payload);
            }
            break;
          }

          case 'history':
            if (Array.isArray(data.messages) && data.messages.length > 0) {
              setMessages(data.messages);
            }
            break;

          case 'tool_start':
            setActiveToolEvents((prev) => [
              ...prev,
              { type: 'tool_start', tool: data.tool, input: data.input, timestamp: data.timestamp },
            ]);
            break;

          case 'tool_result':
            setActiveToolEvents((prev) => [
              ...prev.filter((t) => t.tool !== data.tool || t.type !== 'tool_start'),
              { type: 'tool_result', tool: data.tool, summary: data.summary, timestamp: data.timestamp },
            ]);
            break;

          case 'delta':
            setMessages((prev) => {
              const last = prev[prev.length - 1];
              if (last && last.role === 'assistant' && last.isStreaming) {
                return [
                  ...prev.slice(0, -1),
                  { ...last, text: last.text + data.text },
                ];
              } else {
                return [
                  ...prev,
                  {
                    id: newMessageId(),
                    role: 'assistant',
                    text: data.text,
                    timestamp: new Date().toISOString(),
                    isStreaming: true,
                  },
                ];
              }
            });
            break;

          case 'thought_delta':
            setMessages((prev) => {
              const last = prev[prev.length - 1];
              if (last && last.role === 'assistant' && last.isStreaming) {
                return [
                  ...prev.slice(0, -1),
                  { ...last, thought: (last.thought || '') + data.text },
                ];
              } else {
                return [
                  ...prev,
                  {
                    id: newMessageId(),
                    role: 'assistant',
                    text: '',
                    thought: data.text,
                    timestamp: new Date().toISOString(),
                    isStreaming: true,
                  },
                ];
              }
            });
            break;

          case 'chart_image': {
            const rawChart = data.data || data.image_url || data.image_data;
            const chartSrc = rawChart?.startsWith('data:') ? rawChart : rawChart ? `data:image/png;base64,${rawChart}` : undefined;
            setMessages((prev) => [
              ...prev,
              {
                id: newMessageId(),
                role: 'assistant',
                text: data.caption || '📊 Market Chart Visualization',
                chart_image: chartSrc,
                timestamp: new Date().toISOString(),
              },
            ]);
            break;
          }

          case 'file_download': {
            const rawData = typeof data.data === 'string' ? data.data.trim() : '';
            const rawUrl = typeof (data.url || data.download_url) === 'string' ? String(data.url || data.download_url).trim() : '';
            let safeFileUrl = '#';
            if (rawData && /^[A-Za-z0-9+/=\s]+$/.test(rawData)) {
              safeFileUrl = `data:application/octet-stream;base64,${rawData.replace(/\s+/g, '')}`;
            } else if (rawUrl) {
              try {
                const activeNode = nodeRegistry.getActiveNode();
                const originBase =
                  activeNode?.lastHealthyEndpoint || activeNode?.endpoints[0] || window.location.origin;
                const parsed = new URL(rawUrl, originBase);
                const host = parsed.hostname.toLowerCase();
                const isLoopbackHttp =
                  parsed.protocol === 'http:' &&
                  new Set(['127.0.0.1', 'localhost', '::1', '[::1]']).has(host);
                if (parsed.protocol === 'https:' || isLoopbackHttp) {
                  safeFileUrl = parsed.href;
                }
              } catch {
                // Reject malformed or dangerous URL scheme (e.g. javascript:, data:text/html)
              }
            }
            const safeFilename = String(data.filename || 'report.pdf').replace(/[^a-zA-Z0-9._-]/g, '_');
            setMessages((prev) => [
              ...prev,
              {
                id: newMessageId(),
                role: 'assistant',
                text: data.text || `📥 File ready to download: ${safeFilename}`,
                file_download: {
                  url: safeFileUrl,
                  filename: safeFilename,
                },
                timestamp: new Date().toISOString(),
              },
            ]);
            break;
          }

          case 'complete':
            setIsProcessing(false);
            setMessages((prev) => {
              const last = prev[prev.length - 1];
              if (last && last.role === 'assistant' && last.isStreaming) {
                return [
                  ...prev.slice(0, -1),
                  {
                    ...last,
                    text: data.text || last.text,
                    isStreaming: false,
                    toolsUsed: data.tools_used,
                  },
                ];
              } else {
                return [
                  ...prev,
                  {
                    id: newMessageId(),
                    role: 'assistant',
                    text: data.text,
                    timestamp: new Date().toISOString(),
                    isStreaming: false,
                    toolsUsed: data.tools_used,
                  },
                ];
              }
            });
            break;

          case 'open_approvals': {
            const rawList = Array.isArray(data.requests) ? data.requests : [];
            const normalized: ChatProposedAction[] = rawList
              .map((req: Record<string, unknown>) => ({
                action_id: String(req.action_id || req.token || req.id || ''),
                action_type: String(req.action_type || 'trade_proposal'),
                description: typeof req.description === 'string' ? req.description : undefined,
                params:
                  req.params && typeof req.params === 'object'
                    ? (req.params as Record<string, unknown>)
                    : req.details && typeof req.details === 'object'
                      ? (req.details as Record<string, unknown>)
                      : undefined,
                status: 'pending' as const,
              }))
              .filter((a: ChatProposedAction) => Boolean(a.action_id));
            if (normalized.length > 0) {
              setMessages((prev) => {
                const existingIds = new Set(prev.map((m) => m.pendingAction?.action_id).filter(Boolean));
                const additions: ChatMessage[] = normalized
                  .filter((a) => !existingIds.has(a.action_id))
                  .map((a) => ({
                    id: `appr-${a.action_id}`,
                    role: 'assistant',
                    text: `📋 Pending Approval: ${a.description || a.action_type}`,
                    timestamp: new Date().toISOString(),
                    pendingAction: a,
                  }));
                return additions.length > 0 ? [...prev, ...additions] : prev;
              });
            }
            break;
          }

          case 'approval_request':
            setMessages((prev) => [
              ...prev,
              {
                id: newMessageId(),
                role: 'assistant',
                text: `📋 Proposed Trade Action: ${data.action.description || 'Order approval required'}`,
                timestamp: new Date().toISOString(),
                pendingAction: data.action as ChatProposedAction,
              },
            ]);
            break;

          case 'approval_resolved': {
            const resolvedId = String(data.action_id || '');
            if (resolvedId) {
              const resolvedStatus = String(data.status || 'resolved').toUpperCase();
              setMessages((prev) =>
                prev.map((m) =>
                  m.pendingAction?.action_id === resolvedId
                    ? { ...m, pendingAction: undefined, text: `${m.text} [Resolved: ${resolvedStatus}]` }
                    : m,
                ),
              );
            }
            break;
          }

          case 'interrupted':
            setIsProcessing(false);
            setMessages((prev) => [
              ...prev,
              {
                id: newMessageId(),
                role: 'system',
                text: '⚠️ Turn was interrupted by user.',
                timestamp: new Date().toISOString(),
              },
            ]);
            break;

          case 'error':
            setIsProcessing(false);
            setMessages((prev) => [
              ...prev,
              {
                id: newMessageId(),
                role: 'system',
                text: `❌ ${data.message || 'An error occurred during chat turn.'}`,
                timestamp: new Date().toISOString(),
              },
            ]);
            break;

          case 'session_reset':
            setIsProcessing(false);
            setActiveToolEvents([]);
            setMessages([]);
            break;

          case 'ui_command': {
            const cmdRes = useDashboardStore.getState().applyUiBridgeCommand(data as Record<string, unknown>);
            if (ws.readyState === WebSocket.OPEN) {
              ws.send(
                JSON.stringify({
                  type: 'ui_state',
                  command_id: data.command_id,
                  ok: cmdRes.ok,
                  state: cmdRes.state,
                  snapshot: cmdRes.snapshot,
                  error: cmdRes.error,
                }),
              );
            }
            break;
          }
        }
      } catch (err) {
        console.error('Failed processing WebSocket message:', err);
      }
    };

    ws.onerror = (err) => {
      console.warn('[AgentChatWS] Socket encountered error:', err);
      setIsProcessing(false);
    };

    ws.onclose = (ev) => {
      if (pingTimerRef.current) clearInterval(pingTimerRef.current);
      if (!isMountedRef.current || gen !== connectGenRef.current) return;
      isAuthenticatedRef.current = false;
      setWsConnected(false);
      setIsProcessing(false);
      reconnectAttemptsRef.current += 1;
      if (ev.code === 1008 && sessionIdRef.current) {
        sessionIdRef.current = null;
        hydratedSessionRef.current = null;
        setSessionId(null);
        writeStoredSessionId(null);
      }
      if (ev.code === 1008 && reconnectAttemptsRef.current >= 5) {
        return;
      }
      const delay = computeWsReconnectDelay(ev.code, reconnectAttemptsRef.current);
      clearTimeout(reconnectTimerRef.current);
      reconnectTimerRef.current = setTimeout(() => {
        void connect();
      }, delay);
    };

    socketRef.current = ws;
  }, []);

  useEffect(() => {
    isMountedRef.current = true;
    void connect();

    const handleAuthTokenChanged = (ev: Event) => {
      const hasToken = Boolean((ev as CustomEvent<{ hasToken?: boolean }>).detail?.hasToken);
      if (hasToken) {
        reconnectAttemptsRef.current = 0;
        void connect();
      } else {
        connectGenRef.current += 1;
        clearTimeout(reconnectTimerRef.current);
        if (pingTimerRef.current) clearInterval(pingTimerRef.current);
        cleanupWebSocket(socketRef.current);
        socketRef.current = null;
        isAuthenticatedRef.current = false;
        setWsConnected(false);
        setIsProcessing(false);
      }
    };

    const handleResumeSession = (ev: Event) => {
      const targetSid = (ev as CustomEvent<{ sessionId?: string }>).detail?.sessionId?.trim();
      if (!targetSid) return;
      clearTimeout(reconnectTimerRef.current);
      if (pingTimerRef.current) clearInterval(pingTimerRef.current);
      reconnectAttemptsRef.current = 0;
      lastSeqRef.current = 0;
      sessionIdRef.current = targetSid;
      hydratedSessionRef.current = null;
      setSessionId(targetSid);
      writeStoredSessionId(targetSid);
      setIsProcessing(false);
      setActiveToolEvents([]);
      setMessages([]);
      void connect();
    };

    const handleNodeChanged = () => {
      connectGenRef.current += 1;
      clearTimeout(reconnectTimerRef.current);
      if (pingTimerRef.current) clearInterval(pingTimerRef.current);
      cleanupWebSocket(socketRef.current);
      socketRef.current = null;
      isAuthenticatedRef.current = false;
      reconnectAttemptsRef.current = 0;
      lastSeqRef.current = 0;
      sessionIdRef.current = null;
      hydratedSessionRef.current = null;
      setSessionId(null);
      writeStoredSessionId(null);
      setWsConnected(false);
      setIsProcessing(false);
      setActiveToolEvents([]);
      setMessages([]);
      if (!nodeRegistry.isZeroNodeIdle() && !nodeRegistry.isAwaitingNativeBootstrap()) {
        void connect();
      }
    };

    window.addEventListener(AUTH_TOKEN_CHANGED_EVENT, handleAuthTokenChanged);
    window.addEventListener(RESUME_CHAT_SESSION_EVENT, handleResumeSession);
    window.addEventListener(NODE_CHANGED_EVENT, handleNodeChanged);
    return () => {
      isMountedRef.current = false;
      connectGenRef.current += 1;
      window.removeEventListener(AUTH_TOKEN_CHANGED_EVENT, handleAuthTokenChanged);
      window.removeEventListener(RESUME_CHAT_SESSION_EVENT, handleResumeSession);
      window.removeEventListener(NODE_CHANGED_EVENT, handleNodeChanged);
      clearTimeout(reconnectTimerRef.current);
      if (pingTimerRef.current) clearInterval(pingTimerRef.current);
      cleanupWebSocket(socketRef.current);
      socketRef.current = null;
      setWsConnected(false);
      setIsProcessing(false);
    };
  }, [connect]);

  const sendMessage = useCallback(
    (text: string, model: string = 'auto', attachments: UploadRefResponse[] = []) => {
      const cleanText = text.trim();
      const hasAttachments = Array.isArray(attachments) && attachments.length > 0;
      if ((!cleanText && !hasAttachments) || !socketRef.current || socketRef.current.readyState !== WebSocket.OPEN) {
        return;
      }

      const displayText =
        cleanText ||
        `Attached ${attachments.map((a) => a.filename || a.upload_id).join(', ')}`;
      const userMsg: ChatMessage = {
        id: newMessageId(),
        role: 'user',
        text: displayText,
        timestamp: new Date().toISOString(),
        ...(hasAttachments
          ? {
              attachments: attachments.map((a) => ({
                upload_id: a.upload_id,
                locator: a.locator,
                kind: a.kind,
                name: a.filename || a.upload_id,
                mime_type: a.mime_type,
                meta_label: a.meta_label,
              })),
            }
          : {}),
      };

      setMessages((prev) => [...prev, userMsg]);
      setIsProcessing(true);
      setActiveToolEvents([]);

      const payload: Record<string, unknown> = {
        type: 'message',
        text: cleanText,
        model,
      };
      if (hasAttachments) {
        payload.attachments = attachments.map((a) => ({
          upload_id: a.upload_id,
          locator: a.locator,
          kind: a.kind || 'image',
          mime_type: a.mime_type,
          filename: a.filename,
        }));
      }
      socketRef.current.send(JSON.stringify(payload));
    },
    [],
  );

  const interrupt = useCallback(() => {
    if (socketRef.current && socketRef.current.readyState === WebSocket.OPEN) {
      socketRef.current.send(JSON.stringify({ type: 'interrupt' }));
    }
  }, []);

  const respondApproval = useCallback(
    (actionId: string, decision: 'allow_once' | 'allow_session' | 'deny') => {
      if (!socketRef.current || socketRef.current.readyState !== WebSocket.OPEN) return;

      socketRef.current.send(
        JSON.stringify({
          type: 'approval_response',
          action_id: actionId,
          decision,
        })
      );

      setMessages((prev) =>
        prev.map((m) =>
          m.pendingAction?.action_id === actionId
            ? { ...m, pendingAction: undefined, text: `${m.text} [Decision: ${decision.toUpperCase()}]` }
            : m
        )
      );
    },
    []
  );

  const startNewSession = useCallback(() => {
    clearTimeout(reconnectTimerRef.current);
    if (pingTimerRef.current) clearInterval(pingTimerRef.current);
    reconnectAttemptsRef.current = 0;
    lastSeqRef.current = 0;
    sessionIdRef.current = null;
    hydratedSessionRef.current = null;
    setSessionId(null);
    writeStoredSessionId(null);
    setIsProcessing(false);
    setActiveToolEvents([]);
    setMessages([]);
    void connect();
  }, [connect]);

  return {
    messages,
    wsConnected,
    isProcessing,
    activeToolEvents,
    tierModels,
    sessionId,
    sendMessage,
    interrupt,
    respondApproval,
    startNewSession,
  };
}
