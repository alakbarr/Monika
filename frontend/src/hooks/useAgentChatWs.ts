// ==============================================================================
// File: src/hooks/useAgentChatWs.ts
// Description: Custom hook encapsulating Agent Chat WebSocket connection & lifecycle
// ==============================================================================

import { useState, useRef, useEffect, useCallback } from 'react';
import { api, getStoredToken } from '../lib/api';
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

const DEFAULT_WELCOME: ChatMessage = {
  id: 'welcome',
  role: 'assistant',
  text: `### Monika Autonomous Trading Desk Console

Welcome to the interactive execution and research console. Ready to assist with live desk operations:

• **Market Analysis**: Evaluate instruments (e.g., *"analyze XAUUSD"* or *"evaluate EURUSD"*).
• **Portfolio & Positions**: Review open tickets, pending triggers, and account equity.
• **Risk Governance**: Audit daily drawdown thresholds, portfolio heat, and RiskGate compliance.
• **Macro & Catalyst Research**: Inspect economic calendar releases and cross-asset sentiment.

Enter an analytical query or execution directive below to begin.`,
  timestamp: new Date().toISOString(),
};

export function useAgentChatWs() {
  const [messages, setMessages] = useState<ChatMessage[]>([DEFAULT_WELCOME]);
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
  const reconnectAttemptsRef = useRef<number>(0);
  const reconnectTimerRef = useRef<ReturnType<typeof setTimeout> | undefined>(undefined);
  const pingTimerRef = useRef<ReturnType<typeof setInterval> | undefined>(undefined);

  const connect = useCallback(async () => {
    if (socketRef.current) {
      try {
        socketRef.current.onclose = null;
        socketRef.current.close();
      } catch {
        // ignore
      }
    }

    let authParam = '';
    try {
      const ticketRes = await api.createWsTicket();
      if (ticketRes?.ticket) {
        authParam = `?ticket=${encodeURIComponent(ticketRes.ticket)}`;
      }
    } catch {
      // Fallback: unauthenticated or offline
    }

    if (!isMountedRef.current) return;

    const protocol = location.protocol === 'https:' ? 'wss:' : 'ws:';
    const host = location.host;
    const queryParts: string[] = [];
    if (lastSeqRef.current > 0) queryParts.push(`since_seq=${lastSeqRef.current}`);
    if (sessionIdRef.current) queryParts.push(`session_id=${encodeURIComponent(sessionIdRef.current)}`);
    if (authParam) queryParts.push(authParam.replace(/^\?/, ''));
    const queryString = queryParts.length > 0 ? `?${queryParts.join('&')}` : '';
    const url = `${protocol}//${host}/ws/agent-chat${queryString}`;

    const ws = new WebSocket(url);

    ws.onopen = () => {
      if (!isMountedRef.current) {
        ws.close();
        return;
      }
      reconnectAttemptsRef.current = 0;
      setWsConnected(true);

      // Fallback: If ticket was not provided in query param, authenticate in-band immediately
      if (!authParam) {
        const apiKey = getStoredToken();
        if (apiKey && ws.readyState === WebSocket.OPEN) {
          ws.send(JSON.stringify({ type: 'authenticate', token: apiKey }));
        }
      }

      if (pingTimerRef.current) clearInterval(pingTimerRef.current);
      pingTimerRef.current = setInterval(() => {
        if (ws.readyState === WebSocket.OPEN) {
          ws.send('ping');
        }
      }, 25_000);
    };

    ws.onmessage = (event) => {
      if (!isMountedRef.current) return;
      try {
        if (event.data === 'pong') return;
        const data = JSON.parse(event.data);
        if (typeof data.seq === 'number') {
          lastSeqRef.current = Math.max(lastSeqRef.current, data.seq);
        }

        switch (data.type) {
          case 'connection_established':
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
                      setMessages((prev) =>
                        prev.length === 1 && prev[0].id === 'welcome'
                          ? rows.map((r, idx) => ({
                              id: `hist-${resolvedSid}-${idx}`,
                              role: r.role === 'user' ? 'user' : 'assistant',
                              text: r.message,
                              timestamp: r.timestamp ?? new Date().toISOString(),
                            }))
                          : prev,
                      );
                    }
                  })
                  .catch(() => {});
              }
            }
            break;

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
                const parsed = new URL(rawUrl, window.location.origin);
                if (parsed.protocol === 'https:') {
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
            setMessages([DEFAULT_WELCOME]);
            break;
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
      if (!isMountedRef.current) return;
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
      const baseDelay =
        ev.code === 1008
          ? 15000
          : Math.min(30000, 1000 * Math.pow(1.5, Math.min(reconnectAttemptsRef.current, 8)));
      const jitter = Math.random() * 800;
      const delay = Math.round(baseDelay + jitter);
      clearTimeout(reconnectTimerRef.current);
      reconnectTimerRef.current = setTimeout(() => {
        if (isMountedRef.current) {
          connect();
        }
      }, delay);
    };

    socketRef.current = ws;
  }, []);

  useEffect(() => {
    isMountedRef.current = true;
    connect();
    return () => {
      isMountedRef.current = false;
      clearTimeout(reconnectTimerRef.current);
      if (pingTimerRef.current) clearInterval(pingTimerRef.current);
      if (socketRef.current) {
        socketRef.current.onclose = null;
        socketRef.current.close();
      }
      setWsConnected(false);
      setIsProcessing(false);
    };
  }, [connect]);

  const sendMessage = useCallback((text: string, model: string = 'auto') => {
    if (!text.trim() || !socketRef.current || socketRef.current.readyState !== WebSocket.OPEN) return;

    const userMsg: ChatMessage = {
      id: newMessageId(),
      role: 'user',
      text: text.trim(),
      timestamp: new Date().toISOString(),
    };

    setMessages((prev) => [...prev, userMsg]);
    setIsProcessing(true);
    setActiveToolEvents([]);

    socketRef.current.send(
      JSON.stringify({
        type: 'message',
        text: text.trim(),
        model,
      })
    );
  }, []);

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

  const clearMessages = useCallback(() => {
    if (socketRef.current && socketRef.current.readyState === WebSocket.OPEN) {
      socketRef.current.send(JSON.stringify({ type: 'reset_session' }));
    }
  }, []);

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
    setMessages([DEFAULT_WELCOME]);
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
    clearMessages,
    startNewSession,
  };
}
