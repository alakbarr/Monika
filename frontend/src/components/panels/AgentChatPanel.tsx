import React, { useEffect, useState, useRef } from 'react';
import { Badge } from '../ui/Badge';
import { MarkdownRenderer } from '../ui/MarkdownRenderer';
import { TypewriterButton } from '../ui/TypewriterButton';
import { ApprovalModal, type TradeApprovalRequest } from '../ui/ApprovalModal';
import { useDashboardStore } from '../../store/dashboardStore';
import { useAgentChatWs } from '../../hooks/useAgentChatWs';
import {
  Bot,
  User,
  Send,
  Square,
  Wrench,
  Check,
  X,
  ShieldCheck,
  Maximize2,
} from 'lucide-react';

export const AgentChatPanel: React.FC = () => {
  const { userRole, fetchUserRole } = useDashboardStore();
  const {
    messages,
    wsConnected,
    isProcessing,
    activeToolEvents,
    tierModels,
    sendMessage,
    interrupt,
    respondApproval,
    clearMessages,
  } = useAgentChatWs();

  const [inputText, setInputText] = useState<string>('');
  const [selectedModel, setSelectedModel] = useState<string>('auto');
  const [modalRequest, setModalRequest] = useState<TradeApprovalRequest | null>(null);
  const [nowMs, setNowMs] = useState<number>(() => Date.now());
  const messagesEndRef = useRef<HTMLDivElement | null>(null);
  const textareaRef = useRef<HTMLTextAreaElement | null>(null);

  const isOperatorOrAdmin = userRole === 'operator' || userRole === 'admin';
  const hasPendingApprovals = messages.some((m) => Boolean(m.pendingAction));

  useEffect(() => {
    if (!hasPendingApprovals) return;
    setNowMs(Date.now());
    const id = setInterval(() => setNowMs(Date.now()), 1000);
    return () => clearInterval(id);
  }, [hasPendingApprovals]);

  const createApprovalRequest = (action: { action_id: string; action_type: string; params?: Record<string, unknown> }): TradeApprovalRequest | null => {
    const p = action.params || {};
    const sym = typeof p.symbol === 'string' ? p.symbol.trim().toUpperCase() : '';
    const vol = Number(p.volume ?? p.lot_size);
    if (!sym || !Number.isFinite(vol) || vol <= 0) {
      return null;
    }
    return {
      id: action.action_id,
      symbol: sym,
      direction: (String(p.direction || '').toLowerCase() === 'sell' ? 'sell' : 'buy') as 'buy' | 'sell',
      volume: vol,
      entry_price: typeof (p.entry_price ?? p.price) === 'number' ? Number(p.entry_price ?? p.price) : undefined,
      sl: typeof (p.sl ?? p.stop_loss) === 'number' ? Number(p.sl ?? p.stop_loss) : undefined,
      tp: typeof (p.tp ?? p.take_profit) === 'number' ? Number(p.tp ?? p.take_profit) : undefined,
      risk_usd: typeof p.risk_usd === 'number' ? p.risk_usd : undefined,
      risk_pct: typeof p.risk_pct === 'number' ? p.risk_pct : undefined,
      confluence_score: typeof p.confluence_score === 'number' ? p.confluence_score : undefined,
      debate_verdict: typeof p.debate_verdict === 'string' ? p.debate_verdict : undefined,
      reason: typeof p.reason === 'string' && p.reason ? p.reason : `Execute ${action.action_type}`,
      ttl_seconds: 90,
    };
  };

  const scrollToBottom = () => {
    messagesEndRef.current?.scrollIntoView({ behavior: 'smooth' });
  };

  useEffect(() => {
    scrollToBottom();
  }, [messages, activeToolEvents]);

  useEffect(() => {
    if (textareaRef.current) {
      textareaRef.current.style.height = 'auto';
      const scrollH = textareaRef.current.scrollHeight;
      const nextH = Math.min(Math.max(scrollH, 44), 140);
      textareaRef.current.style.height = `${nextH}px`;
    }
  }, [inputText]);

  useEffect(() => {
    fetchUserRole();
  }, [fetchUserRole]);

  const handleSendMessage = () => {
    if (!inputText.trim() || !wsConnected || isProcessing) return;
    sendMessage(inputText.trim(), selectedModel);
    setInputText('');
  };

  const handleInterrupt = () => {
    interrupt();
  };

  const handleApproval = (actionId: string, decision: 'allow_once' | 'allow_session' | 'deny') => {
    if (!isOperatorOrAdmin) return;
    respondApproval(actionId, decision);
  };

  return (
    <div
      className="editorial-section swiss-crosshair"
      style={{
        display: 'flex',
        flexDirection: 'column',
        height: 'calc(100vh - 145px)',
        background: 'var(--color-paper-raised)',
        border: '1px solid var(--color-rule)',
        overflow: 'hidden',
      }}
    >
      {/* 1. Editorial Header */}
      <div
        style={{
          padding: '12px 16px',
          display: 'flex',
          alignItems: 'center',
          justifyContent: 'space-between',
          borderBottom: '1px solid var(--color-rule)',
          background: 'var(--color-paper)',
          userSelect: 'none',
          flexWrap: 'wrap',
          gap: '10px',
        }}
      >
        <div style={{ display: 'flex', alignItems: 'center', gap: '12px' }}>
          <div>
            <div className="editorial-kicker">I. AGENT DISPATCH & RESEARCH</div>
            <div
              style={{
                fontFamily: 'var(--font-display)',
                fontSize: '20px',
                color: 'var(--color-ink)',
                marginTop: '2px',
              }}
            >
              Monika Quantitative Research Desk
            </div>
          </div>
          <span
            style={{
              display: 'inline-flex',
              alignItems: 'center',
              gap: '5px',
              fontSize: '11px',
              fontWeight: 600,
              padding: '2px 7px',
              background: 'var(--color-paper-raised)',
              border: '1px solid var(--color-rule)',
              color: wsConnected ? 'var(--color-ledger-green)' : 'var(--color-ledger-red)',
              fontFamily: 'var(--font-precision)',
              letterSpacing: '0.06em',
            }}
          >
            <span
              style={{
                width: 5,
                height: 5,
                background: wsConnected ? 'var(--color-ledger-green)' : 'var(--color-ledger-red)',
              }}
            />
            {wsConnected ? 'ONLINE' : 'DISCONNECTED'}
          </span>
        </div>

        <div style={{ display: 'flex', alignItems: 'center', gap: '8px' }}>
          <div style={{ display: 'flex', alignItems: 'center', gap: '6px' }}>
            <span className="editorial-kicker">ROUTER TIER</span>
            <select
              value={selectedModel}
              onChange={(e) => setSelectedModel(e.target.value)}
              title={
                selectedModel === 'auto'
                  ? 'Auto: Intent-based routing to optimal tier'
                  : `Active Model: ${tierModels[selectedModel] || 'Configured via settings.yaml'}`
              }
              style={{
                height: '28px',
                background: 'var(--color-paper-raised)',
                border: '1px solid var(--color-rule)',
                color: 'var(--color-ink)',
                fontSize: '11px',
                fontFamily: 'var(--font-precision)',
                padding: '0 8px',
                outline: 'none',
                cursor: 'pointer',
                fontWeight: 600,
              }}
            >
              <option value="auto">Auto (Smart Routing)</option>
              <option value="fast">
                Fast Tier (Quick Queries & Low Latency){tierModels.fast ? ` · ${tierModels.fast}` : ''}
              </option>
              <option value="medium">
                Balanced Tier (Operations & Standard){tierModels.medium ? ` · ${tierModels.medium}` : ''}
              </option>
              <option value="complex">
                Reasoning Tier (In-Depth Quant Analysis){tierModels.complex ? ` · ${tierModels.complex}` : ''}
              </option>
              <option value="deep_research">
                Deep Research (Multi-Agent Swarm){tierModels.deep_research ? ` · ${tierModels.deep_research}` : ''}
              </option>
            </select>
            {selectedModel !== 'auto' && tierModels[selectedModel] && (
              <span
                style={{
                  fontSize: '11px',
                  padding: '2px 6px',
                  background: 'var(--color-paper)',
                  border: '1px solid var(--color-rule)',
                  color: 'var(--color-ink-soft)',
                  fontFamily: 'var(--font-precision)',
                  fontWeight: 600,
                  letterSpacing: '0.04em',
                }}
                title={`Active model assigned to ${selectedModel} tier in settings.yaml`}
              >
                ACTIVE: {tierModels[selectedModel]}
              </span>
            )}
          </div>

          <Badge variant={isOperatorOrAdmin ? 'active' : 'neutral'}>
            {(userRole || 'VIEWER').toUpperCase()}
          </Badge>

          <button
            type="button"
            onClick={clearMessages}
            title="Clear console transcript"
            className="editorial-btn editorial-btn--ghost"
            style={{ padding: '4px 10px' }}
          >
            CLEAR
          </button>
        </div>
      </div>

      {/* 2. Protocol Ribbon Status Bar */}
      <div
        style={{
          padding: '5px 16px',
          background: 'var(--color-paper)',
          borderBottom: '1px solid var(--color-rule)',
          display: 'flex',
          alignItems: 'center',
          justifyContent: 'space-between',
          fontSize: '11px',
          fontFamily: 'var(--font-precision)',
          color: 'var(--color-ink-muted)',
          letterSpacing: '0.08em',
          userSelect: 'none',
        }}
      >
        <span>PROTOCOL: WS/JSON-RPC · FULL DUPLEX</span>
        <span>CHANNEL: AI-DISPATCH-MAIN · SESSION: {(userRole || 'VIEWER').toUpperCase()}</span>
      </div>

      {/* 3. Transcript Viewport */}
      <div
        className="telegraph-viewport"
        style={{
          flex: 1,
          overflowY: 'auto',
          display: 'flex',
          flexDirection: 'column',
          gap: '16px',
          padding: '18px',
        }}
      >
        {messages.length === 0 && (
          <div
            style={{
              margin: 'auto',
              maxWidth: '560px',
              textAlign: 'center',
              display: 'flex',
              flexDirection: 'column',
              alignItems: 'center',
              gap: '16px',
              padding: '24px 16px',
            }}
          >
            <div
              style={{
                width: '42px',
                height: '42px',
                borderRadius: '50%',
                background: 'var(--color-surface)',
                border: '1px solid var(--color-rule)',
                display: 'flex',
                alignItems: 'center',
                justifyContent: 'center',
                color: 'var(--color-brass)',
              }}
            >
              <Bot size={22} />
            </div>
            <div>
              <div
                style={{
                  fontFamily: 'var(--font-display)',
                  fontSize: 'var(--text-title-sm)',
                  fontWeight: 600,
                  color: 'var(--color-ink)',
                }}
              >
                Monika Quantitative Desk Dispatch
              </div>
              <p
                style={{
                  fontSize: '12px',
                  color: 'var(--color-ink-muted)',
                  marginTop: '4px',
                  fontFamily: 'var(--font-precision)',
                }}
              >
                Submit autonomous market analysis, trade validation, or portfolio diagnostics queries below.
              </p>
            </div>
            <div
              style={{
                display: 'flex',
                flexWrap: 'wrap',
                gap: '8px',
                justifyContent: 'center',
                marginTop: '8px',
              }}
            >
              {[
                'Analyze EURUSD market structure and order flow',
                'Assess current portfolio risk and drawdowns',
                'Review high-impact macroeconomic calendar events',
                'Inspect open trade tickets and trailing stops',
              ].map((starter) => (
                <button
                  key={starter}
                  type="button"
                  onClick={() => {
                    setInputText(starter);
                    textareaRef.current?.focus();
                  }}
                  style={{
                    background: 'var(--color-surface)',
                    border: '1px solid var(--color-rule)',
                    borderRadius: '3px',
                    padding: '6px 12px',
                    fontSize: '11px',
                    fontFamily: 'var(--font-precision)',
                    color: 'var(--color-ink)',
                    cursor: 'pointer',
                    transition: 'all 0.15s ease',
                  }}
                >
                  {starter} →
                </button>
              ))}
            </div>
          </div>
        )}

        {messages.map((msg) => (
          <div
            key={msg.id}
            style={{
              display: 'flex',
              flexDirection: 'column',
              alignItems: msg.role === 'user' ? 'flex-end' : 'flex-start',
              gap: '5px',
            }}
          >
            {/* Sender & Timestamp */}
            <div
              style={{
                display: 'flex',
                alignItems: 'center',
                gap: '6px',
                fontSize: '11px',
                fontWeight: 600,
                color: msg.role === 'user' ? 'var(--color-ink-muted)' : 'var(--color-ink-soft)',
                fontFamily: 'var(--font-precision)',
                letterSpacing: '0.08em',
              }}
            >
              {msg.role === 'user' ? (
                <>
                  <span>OPERATOR DISPATCH</span>
                  <User size={11} />
                </>
              ) : (
                <>
                  <Bot size={12} />
                  <span>MONIKA QUANTITATIVE DESK</span>
                </>
              )}
            </div>

            {/* Message Block */}
            <div
              style={{
                maxWidth: msg.role === 'user' ? '82%' : '86%',
                padding: '14px 18px',
                background: 'var(--color-paper-raised)',
                border: '1px solid var(--color-rule)',
                borderLeft: msg.role !== 'user' && msg.role !== 'system'
                  ? '2px solid var(--color-ink)'
                  : undefined,
                color: 'var(--color-ink)',
                fontFamily: 'var(--font-sans)',
                fontSize: '13px',
                lineHeight: '1.65',
                wordBreak: 'break-word',
                ...(msg.role === 'system'
                  ? {
                      background: 'var(--color-loss-bg)',
                      border: '1px solid var(--color-ledger-red)',
                      color: 'var(--color-ledger-red)',
                    }
                  : {}),
              }}
            >
              <MarkdownRenderer content={msg.text} isStreaming={msg.isStreaming} />

              {/* HITL 3-Tier Approval Slip */}
              {msg.pendingAction && (() => {
                const approvalReq = createApprovalRequest(msg.pendingAction);
                const createdMs = Date.parse(msg.timestamp);
                const elapsedSec = Number.isFinite(createdMs) ? Math.max(0, Math.floor((nowMs - createdMs) / 1000)) : 0;
                const remainingSec = Math.max(0, 90 - elapsedSec);
                const isExpired = remainingSec === 0;
                const canAuthorize = isOperatorOrAdmin && !isExpired && approvalReq !== null;
                return (
                <div
                  style={{
                    marginTop: '14px',
                    padding: '14px',
                    background: 'var(--color-paper)',
                    border: '1px solid var(--color-rule-strong)',
                    color: 'var(--color-ink)',
                    fontFamily: 'var(--font-precision)',
                    display: 'flex',
                    flexDirection: 'column',
                    gap: '8px',
                  }}
                >
                  <div style={{ display: 'flex', alignItems: 'center', justifyContent: 'space-between' }}>
                    <span className="editorial-kicker" style={{ color: 'var(--color-accent)' }}>
                      HITL — ORDER AUTHORIZATION SLIP
                    </span>
                    <Badge variant={isExpired ? 'loss' : 'warn'}>
                      {isExpired ? 'EXPIRED' : `EXPIRES ${remainingSec}S`}
                    </Badge>
                  </div>

                  {!approvalReq && (
                    <div style={{ fontSize: '11px', color: 'var(--color-ledger-red)', fontWeight: 700 }}>
                      Proposal blocked (Fail-Closed): missing valid instrument symbol or positive volume.
                    </div>
                  )}

                  <div style={{ fontSize: '11px', color: 'var(--color-ink)', fontFamily: 'var(--font-precision)', lineHeight: 1.5, display: 'flex', flexDirection: 'column', gap: '6px' }}>
                    <div>
                      <strong>ACTION:</strong> {msg.pendingAction.action_type.toUpperCase()}
                    </div>
                    <div style={{ display: 'flex', flexWrap: 'wrap', gap: '6px' }}>
                      {Object.entries(msg.pendingAction.params || {}).map(([pk, pv]) => (
                        <span
                          key={pk}
                          style={{
                            padding: '2px 8px',
                            background: 'var(--color-surface)',
                            border: '1px solid var(--color-rule)',
                            borderRadius: '2px',
                            fontSize: '11px',
                          }}
                        >
                          <strong style={{ color: 'var(--color-ink-muted)', textTransform: 'uppercase' }}>{pk}:</strong>{' '}
                          {typeof pv === 'object' && pv !== null ? JSON.stringify(pv) : String(pv ?? '—')}
                        </span>
                      ))}
                    </div>
                  </div>

                  <div style={{ display: 'flex', gap: '8px', marginTop: '6px', flexWrap: 'wrap' }}>
                    <TypewriterButton
                      size="sm"
                      variant="primary"
                      onClick={() => handleApproval(msg.pendingAction!.action_id, 'allow_once')}
                      disabled={!canAuthorize}
                    >
                      <Check size={12} /> AUTHORIZE ONCE
                    </TypewriterButton>

                    <TypewriterButton
                      size="sm"
                      onClick={() => handleApproval(msg.pendingAction!.action_id, 'allow_session')}
                      disabled={!canAuthorize}
                    >
                      <ShieldCheck size={12} /> 4H SESSION PERMIT
                    </TypewriterButton>

                    <TypewriterButton
                      size="sm"
                      onClick={() => {
                        if (approvalReq) setModalRequest(approvalReq);
                      }}
                      disabled={!approvalReq}
                      title="Open interactive R:R ladder and order review modal"
                    >
                      <Maximize2 size={12} /> EXPAND ORDER LADDER
                    </TypewriterButton>

                    <TypewriterButton
                      size="sm"
                      variant="danger"
                      onClick={() => handleApproval(msg.pendingAction!.action_id, 'deny')}
                      disabled={!isOperatorOrAdmin}
                    >
                      <X size={12} /> REJECT PROPOSAL
                    </TypewriterButton>
                  </div>

                  {!isOperatorOrAdmin && (
                    <span style={{ fontSize: '11px', color: 'var(--color-ledger-red)' }}>
                      * Operator or Admin privileges required to authorize trade execution.
                    </span>
                  )}
                </div>
                );
              })()}

              {msg.toolsUsed && msg.toolsUsed.length > 0 && (
                <div style={{ marginTop: '10px', display: 'flex', flexWrap: 'wrap', gap: '6px' }}>
                  {msg.toolsUsed.map((t: string) => (
                    <span
                      key={t}
                      style={{
                        fontSize: '11px',
                        padding: '2px 8px',
                        background: 'var(--color-paper)',
                        border: '1px solid var(--color-rule)',
                        color: 'var(--color-ink-soft)',
                        fontFamily: 'var(--font-precision)',
                        fontWeight: 600,
                      }}
                    >
                      TOOL · {t}
                    </span>
                  ))}
                </div>
              )}
            </div>
          </div>
        ))}

        {/* Active Tool Calling Indicators */}
        {activeToolEvents.length > 0 && (
          <div style={{ display: 'flex', flexDirection: 'column', gap: '6px', margin: '4px 0' }}>
            {activeToolEvents.map((evt, idx) => (
              <div
                key={evt.tool + idx}
                style={{
                  display: 'flex',
                  alignItems: 'center',
                  gap: '8px',
                  fontSize: '11px',
                  fontFamily: 'var(--font-precision)',
                  fontWeight: 600,
                  color: evt.type === 'tool_start' ? 'var(--color-ink)' : 'var(--color-ledger-green)',
                  background: 'var(--color-paper-raised)',
                  padding: '6px 12px',
                  border: '1px solid var(--color-rule)',
                  width: 'fit-content',
                }}
              >
                <Wrench size={12} />
                <span>
                  {evt.type === 'tool_start' ? `Executing tool '${evt.tool}'...` : `Tool '${evt.tool}' → ${evt.summary}`}
                </span>
              </div>
            ))}
          </div>
        )}

        <div ref={messagesEndRef} />
      </div>

      {/* 4. Editorial Input Bar */}
      <div
        style={{
          padding: '12px 16px',
          background: 'var(--color-paper-raised)',
          borderTop: '1px solid var(--color-rule)',
          display: 'flex',
          gap: '12px',
          alignItems: 'stretch',
        }}
      >
        <textarea
          ref={textareaRef}
          value={inputText}
          disabled={!wsConnected}
          aria-label="Enter trading instruction or agent research query"
          onChange={(e) => setInputText(e.target.value)}
          onKeyDown={(e) => {
            if (e.key === 'Enter' && !e.shiftKey) {
              e.preventDefault();
              handleSendMessage();
            }
          }}
          placeholder={
            wsConnected
              ? "Enter trade instruction or analysis query (e.g., 'analyze EURUSD')... Press Enter to dispatch"
              : "Connecting to trading desk gateway..."
          }
          rows={2}
          style={{
            flex: 1,
            padding: '10px 14px',
            background: 'var(--color-paper)',
            border: '1px solid var(--color-rule)',
            color: 'var(--color-ink)',
            fontSize: '12px',
            outline: 'none',
            resize: 'none',
            fontFamily: 'var(--font-precision)',
          }}
        />

        <div style={{ display: 'flex', flexDirection: 'column', gap: '8px' }}>
          {isProcessing ? (
            <TypewriterButton
              variant="danger"
              onClick={handleInterrupt}
              title="Interrupt AI Execution"
              style={{ height: '100%' }}
            >
              <Square size={13} /> HALT
            </TypewriterButton>
          ) : (
            <TypewriterButton
              variant="primary"
              onClick={handleSendMessage}
              disabled={!inputText.trim() || !wsConnected}
              style={{ height: '100%' }}
            >
              <Send size={13} /> DISPATCH
            </TypewriterButton>
          )}
        </div>
      </div>

      {/* HITL Visual Approval Modal */}
      <ApprovalModal
        isOpen={!!modalRequest}
        request={modalRequest}
        onAllowOnce={(id) => {
          handleApproval(id, 'allow_once');
          setModalRequest(null);
        }}
        onAllowSession={(id) => {
          handleApproval(id, 'allow_session');
          setModalRequest(null);
        }}
        onDeny={(id) => {
          handleApproval(id, 'deny');
          setModalRequest(null);
        }}
        onClose={() => setModalRequest(null)}
      />
    </div>
  );
};
