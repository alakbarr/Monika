import React, { useEffect, useState, useRef } from 'react';
import { MarkdownRenderer } from '../ui/MarkdownRenderer';
import { ApprovalModal, type TradeApprovalRequest } from '../ui/ApprovalModal';
import { MonikaInfiniteIcon } from '../ui/MonikaInfiniteIcon';
import { api } from '../../lib/api';
import { useDashboardStore } from '../../store/dashboardStore';
import { useAgentChatWs } from '../../hooks/useAgentChatWs';
import type { UploadRefResponse } from '../../types/openapi';
import { Paperclip, Plus, Send, Square, Wrench, X } from 'lucide-react';
import { ChatApprovalCard } from './chat/ChatApprovalCard';

export const AgentChatPanel: React.FC = () => {
  const { userRole, fetchUserRole } = useDashboardStore();
  const {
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
  } = useAgentChatWs();

  const [inputText, setInputText] = useState<string>('');
  const [selectedModel, setSelectedModel] = useState<string>('auto');
  const [modalRequest, setModalRequest] = useState<TradeApprovalRequest | null>(null);
  const [nowMs, setNowMs] = useState<number>(() => Date.now());
  const [attachedFiles, setAttachedFiles] = useState<UploadRefResponse[]>([]);
  const [isUploading, setIsUploading] = useState<boolean>(false);
  const [uploadError, setUploadError] = useState<string | null>(null);
  const messagesEndRef = useRef<HTMLDivElement | null>(null);
  const textareaRef = useRef<HTMLTextAreaElement | null>(null);
  const fileInputRef = useRef<HTMLInputElement | null>(null);

  const isOperatorOrAdmin = userRole === 'operator' || userRole === 'admin';
  const hasPendingApprovals = messages.some((m) => Boolean(m.pendingAction));

  const lightModel = tierModels.fast || '';
  const mediumModel = tierModels.medium || '';
  const complexModel = tierModels.complex || tierModels.deep || '';

  useEffect(() => {
    if (!hasPendingApprovals) return;
    setNowMs(Date.now());
    const id = setInterval(() => setNowMs(Date.now()), 1000);
    return () => clearInterval(id);
  }, [hasPendingApprovals]);

  useEffect(() => {
    messagesEndRef.current?.scrollIntoView({ behavior: 'smooth' });
  }, [messages, activeToolEvents]);

  useEffect(() => {
    if (textareaRef.current) {
      textareaRef.current.style.height = 'auto';
      const nextH = Math.min(Math.max(textareaRef.current.scrollHeight, 36), 140);
      textareaRef.current.style.height = `${nextH}px`;
    }
  }, [inputText]);

  useEffect(() => {
    fetchUserRole();
  }, [fetchUserRole]);

  const handleSendMessage = () => {
    const cleanText = inputText.trim();
    if ((!cleanText && attachedFiles.length === 0) || !wsConnected || isProcessing) return;
    if (attachedFiles.length > 0) {
      sendMessage(cleanText, selectedModel, attachedFiles);
      setAttachedFiles([]);
    } else {
      sendMessage(cleanText, selectedModel);
    }
    setInputText('');
    setUploadError(null);
  };

  const handleFileChange = async (ev: React.ChangeEvent<HTMLInputElement>) => {
    const file = ev.target.files?.[0];
    ev.target.value = '';
    if (!file) return;
    setIsUploading(true);
    setUploadError(null);
    try {
      const uploaded = await api.uploadChatFile(file, sessionId || 'default');
      setAttachedFiles((prev) => [...prev, uploaded]);
    } catch (err) {
      setUploadError(err instanceof Error ? err.message : 'Failed to upload attachment');
    } finally {
      setIsUploading(false);
    }
  };

  const handleApproval = (actionId: string, decision: 'allow_once' | 'allow_session' | 'deny') => {
    if (!isOperatorOrAdmin) return;
    respondApproval(actionId, decision);
  };

  return (
    <div
      style={{
        display: 'flex',
        flexDirection: 'column',
        height: 'calc(100vh - 188px)',
        minHeight: '420px',
        maxWidth: '880px',
        width: '100%',
        margin: '0 auto',
      }}
    >
      {/* Minimal Top Bar: Status Pill + Model Selector + New Session */}
      <div
        style={{
          padding: '4px 0 12px 0',
          display: 'flex',
          alignItems: 'center',
          justifyContent: 'space-between',
          userSelect: 'none',
          flexWrap: 'wrap',
          gap: '10px',
        }}
      >
        <span
          style={{
            display: 'inline-flex',
            alignItems: 'center',
            gap: '6px',
            fontSize: '11px',
            fontWeight: 600,
            padding: '3px 9px',
            borderRadius: '999px',
            background: wsConnected ? 'var(--color-gain-bg)' : 'var(--color-loss-bg)',
            border: `1px solid ${wsConnected ? 'var(--color-gain-border)' : 'var(--color-loss-border)'}`,
            color: wsConnected ? 'var(--color-gain)' : 'var(--color-loss)',
            fontFamily: 'var(--font-mono)',
            letterSpacing: '0.06em',
          }}
        >
          <span
            style={{
              width: 6,
              height: 6,
              borderRadius: '50%',
              background: wsConnected ? 'var(--color-gain)' : 'var(--color-loss)',
            }}
          />
          {wsConnected ? 'ONLINE' : 'OFFLINE'}
        </span>

        <div style={{ display: 'flex', alignItems: 'center', gap: '8px', flexWrap: 'wrap' }}>
          <div
            style={{
              display: 'inline-flex',
              alignItems: 'center',
              gap: '7px',
              background: 'var(--color-well)',
              border: '1px solid var(--color-rule)',
              borderRadius: 'var(--radius-md)',
              padding: '0 8px 0 10px',
              height: '30px',
            }}
          >
            <label
              htmlFor="chat-model-tier-select"
              style={{
                fontSize: '11px',
                fontWeight: 500,
                color: 'var(--color-ink-muted)',
                fontFamily: 'var(--font-sans)',
              }}
            >
              Model
            </label>
            <select
              id="chat-model-tier-select"
              aria-label="Model"
              value={selectedModel}
              onChange={(e) => setSelectedModel(e.target.value)}
              style={{
                height: '28px',
                background: 'transparent',
                border: 'none',
                color: 'var(--color-ink)',
                fontSize: '11px',
                fontFamily: 'var(--font-mono)',
                padding: '0 4px 0 0',
                outline: 'none',
                cursor: 'pointer',
                fontWeight: 500,
              }}
            >
              <option value="auto">Auto</option>
              <option value="fast">{lightModel ? `Light · ${lightModel}` : 'Light'}</option>
              <option value="medium">{mediumModel ? `Medium · ${mediumModel}` : 'Medium'}</option>
              <option value="complex">{complexModel ? `Complex · ${complexModel}` : 'Complex'}</option>
            </select>
          </div>

          <button
            type="button"
            onClick={startNewSession}
            data-tooltip="Start a new chat session"
            className="editorial-btn editorial-btn--ghost monika-tooltip monika-tooltip--right"
            style={{
              height: '30px',
              padding: '0 11px',
              borderRadius: 'var(--radius-md)',
              display: 'inline-flex',
              alignItems: 'center',
              gap: '5px',
              fontFamily: 'var(--font-sans)',
              fontSize: '12px',
              fontWeight: 500,
            }}
          >
            <Plus size={13} aria-hidden="true" />
            <span>New Session</span>
          </button>
        </div>
      </div>

      {/* Chat Transcript Viewport */}
      <div
        className="telegraph-viewport"
        style={{
          flex: 1,
          overflowY: 'auto',
          display: 'flex',
          flexDirection: 'column',
          gap: '18px',
          padding: '12px 2px 18px 2px',
        }}
      >
        {messages.length === 0 && activeToolEvents.length === 0 && (
          <div
            style={{
              flex: 1,
              display: 'flex',
              alignItems: 'center',
              justifyContent: 'center',
              opacity: 0.24,
              userSelect: 'none',
            }}
            aria-hidden="true"
          >
            <MonikaInfiniteIcon size={34} />
          </div>
        )}

        {messages.map((msg) => (
          <div
            key={msg.id}
            style={{
              display: 'flex',
              flexDirection: 'column',
              alignItems: msg.role === 'user' ? 'flex-end' : 'flex-start',
            }}
          >
            <div
              style={{
                maxWidth: msg.role === 'user' ? '76%' : '90%',
                padding: msg.role === 'user' ? '10px 15px' : msg.role === 'system' ? '10px 14px' : '4px 2px',
                borderRadius:
                  msg.role === 'user'
                    ? '16px 16px 4px 16px'
                    : msg.role === 'system'
                      ? 'var(--radius-md)'
                      : undefined,
                background:
                  msg.role === 'user'
                    ? 'var(--color-well)'
                    : msg.role === 'system'
                      ? 'var(--color-loss-bg)'
                      : 'transparent',
                border:
                  msg.role === 'user'
                    ? '1px solid var(--color-rule-soft)'
                    : msg.role === 'system'
                      ? '1px solid var(--color-loss-border)'
                      : 'none',
                color: msg.role === 'system' ? 'var(--color-loss)' : 'var(--color-ink)',
                fontFamily: 'var(--font-sans)',
                fontSize: '13.5px',
                lineHeight: '1.65',
                wordBreak: 'break-word',
              }}
            >
              <MarkdownRenderer content={msg.text} isStreaming={msg.isStreaming} />

              {msg.attachments && msg.attachments.length > 0 && (
                <div style={{ marginTop: '8px', display: 'flex', flexWrap: 'wrap', gap: '6px' }}>
                  {msg.attachments.map((att, idx) => (
                    <span
                      key={`${att.name}-${idx}`}
                      style={{
                        fontSize: '11px',
                        padding: '2px 8px',
                        borderRadius: 'var(--radius-sm)',
                        background: 'var(--color-surface)',
                        border: '1px solid var(--color-rule)',
                        color: 'var(--color-ink-muted)',
                        fontFamily: 'var(--font-mono)',
                      }}
                    >
                      {att.kind === 'document' ? 'DOC' : 'IMG'} · {att.name}
                    </span>
                  ))}
                </div>
              )}

              {msg.pendingAction && (
                <ChatApprovalCard
                  pendingAction={msg.pendingAction}
                  msgTimestamp={msg.timestamp}
                  nowMs={nowMs}
                  isOperatorOrAdmin={isOperatorOrAdmin}
                  onApproval={handleApproval}
                  onExpandModal={setModalRequest}
                />
              )}

              {msg.toolsUsed && msg.toolsUsed.length > 0 && (
                <div style={{ marginTop: '10px', display: 'flex', flexWrap: 'wrap', gap: '6px' }}>
                  {msg.toolsUsed.map((t: string) => (
                    <span
                      key={t}
                      style={{
                        fontSize: '11px',
                        padding: '2px 8px',
                        borderRadius: 'var(--radius-sm)',
                        background: 'var(--color-well)',
                        border: '1px solid var(--color-rule-soft)',
                        color: 'var(--color-ink-muted)',
                        fontFamily: 'var(--font-mono)',
                        fontWeight: 500,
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
                  fontFamily: 'var(--font-mono)',
                  fontWeight: 500,
                  color: evt.type === 'tool_start' ? 'var(--color-ink)' : 'var(--color-gain)',
                  background: 'var(--color-well)',
                  padding: '6px 12px',
                  border: '1px solid var(--color-rule)',
                  borderRadius: 'var(--radius-md)',
                  width: 'fit-content',
                }}
              >
                <Wrench size={12} />
                <span>
                  {evt.type === 'tool_start'
                    ? `Executing tool '${evt.tool}'...`
                    : `Tool '${evt.tool}' → ${evt.summary}`}
                </span>
              </div>
            ))}
          </div>
        )}
        <div ref={messagesEndRef} />
      </div>

      {uploadError && (
        <div
          role="alert"
          style={{
            marginBottom: '6px',
            padding: '6px 10px',
            borderRadius: 'var(--radius-sm)',
            background: 'var(--color-loss-bg)',
            border: '1px solid var(--color-loss-border)',
            color: 'var(--color-loss)',
            fontSize: '11.5px',
          }}
        >
          {uploadError}
        </div>
      )}

      {attachedFiles.length > 0 && (
        <div style={{ display: 'flex', flexWrap: 'wrap', gap: '6px', marginBottom: '6px' }}>
          {attachedFiles.map((att) => {
            const attLabel = att.filename || att.upload_id;
            return (
              <span
                key={att.upload_id}
                style={{
                  display: 'inline-flex',
                  alignItems: 'center',
                  gap: '6px',
                  padding: '3px 8px',
                  borderRadius: 'var(--radius-sm)',
                  background: 'var(--color-well)',
                  border: '1px solid var(--color-rule)',
                  fontSize: '11px',
                  fontFamily: 'var(--font-mono)',
                  color: 'var(--color-ink)',
                }}
              >
                <span>{attLabel}</span>
                <button
                  type="button"
                  aria-label={`Remove attachment ${attLabel}`}
                  onClick={() => setAttachedFiles((prev) => prev.filter((item) => item.upload_id !== att.upload_id))}
                  style={{
                    background: 'transparent',
                    border: 'none',
                    padding: 0,
                    cursor: 'pointer',
                    color: 'var(--color-ink-muted)',
                    display: 'inline-flex',
                    alignItems: 'center',
                  }}
                >
                  <X size={12} />
                </button>
              </span>
            );
          })}
        </div>
      )}

      {/* Minimalist Composer */}
      <div
        style={{
          padding: '8px 8px 8px 12px',
          background: 'var(--color-well)',
          border: '1px solid var(--color-rule)',
          borderRadius: '14px',
          display: 'flex',
          gap: '10px',
          alignItems: 'flex-end',
        }}
      >
        <input
          ref={fileInputRef}
          type="file"
          aria-label="Upload image or document"
          accept="image/png,image/jpeg,image/webp,.pdf,.docx,.xlsx,.csv,.txt,.md,.json,.yaml,.yml,.py,.log"
          style={{ display: 'none' }}
          onChange={handleFileChange}
        />
        <button
          type="button"
          onClick={() => fileInputRef.current?.click()}
          disabled={!wsConnected || isUploading}
          aria-label="Attach image or document"
          data-tooltip="Attach chart image or document"
          className="editorial-btn monika-tooltip monika-tooltip--top"
          style={{
            width: '36px',
            height: '36px',
            padding: 0,
            borderRadius: '10px',
            display: 'inline-flex',
            alignItems: 'center',
            justifyContent: 'center',
            flexShrink: 0,
            cursor: !wsConnected || isUploading ? 'not-allowed' : 'pointer',
          }}
        >
          <Paperclip size={15} />
        </button>
        <textarea
          ref={textareaRef}
          value={inputText}
          disabled={!wsConnected}
          aria-label="Ask me anything"
          onChange={(e) => setInputText(e.target.value)}
          onKeyDown={(e) => {
            if (e.key === 'Enter' && !e.shiftKey) {
              e.preventDefault();
              handleSendMessage();
            }
          }}
          placeholder={wsConnected ? 'Ask me anything' : 'Connecting...'}
          rows={1}
          style={{
            flex: 1,
            padding: '7px 0',
            background: 'transparent',
            border: 'none',
            color: 'var(--color-ink)',
            fontSize: '13.5px',
            lineHeight: '1.45',
            outline: 'none',
            resize: 'none',
            fontFamily: 'var(--font-sans)',
          }}
        />

        {isProcessing ? (
          <button
            type="button"
            onClick={interrupt}
            aria-label="Stop response"
            data-tooltip="Stop"
            className="editorial-btn editorial-btn-danger monika-tooltip monika-tooltip--top monika-tooltip--right"
            style={{
              width: '36px',
              height: '36px',
              padding: 0,
              borderRadius: '10px',
              display: 'inline-flex',
              alignItems: 'center',
              justifyContent: 'center',
              flexShrink: 0,
              cursor: 'pointer',
            }}
          >
            <Square size={14} />
          </button>
        ) : (
            <button
            type="button"
            onClick={handleSendMessage}
            disabled={(!inputText.trim() && attachedFiles.length === 0) || !wsConnected}
            aria-label="Send message"
            data-tooltip="Send (Enter)"
            className="editorial-btn editorial-btn-primary monika-tooltip monika-tooltip--top monika-tooltip--right"
            style={{
              width: '36px',
              height: '36px',
              padding: 0,
              borderRadius: '10px',
              display: 'inline-flex',
              alignItems: 'center',
              justifyContent: 'center',
              flexShrink: 0,
              cursor: (!inputText.trim() && attachedFiles.length === 0) || !wsConnected ? 'not-allowed' : 'pointer',
            }}
          >
            <Send size={15} />
          </button>
        )}
      </div>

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
