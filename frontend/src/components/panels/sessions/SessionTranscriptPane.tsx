import React, { useState } from 'react';
import { MarkdownRenderer } from '../../ui/MarkdownRenderer';
import type { ConversationMessageItem, ConversationSessionItem } from '../../../types/openapi';
import { Check, Edit3, MessageSquare, Play, Trash2, X } from 'lucide-react';

interface SessionTranscriptPaneProps {
  selectedSession: ConversationSessionItem | undefined;
  messages: ConversationMessageItem[];
  loadingMessages: boolean;
  formatTimestamp: (ts: string | null) => string;
  canResume?: boolean;
  resumeBlockedReason?: string | null;
  canMutate?: boolean;
  onResumeChat?: (sessionId: string) => void;
  onRenameSession?: (sessionId: string, newTitle: string) => Promise<void>;
  onDeleteSession?: (sessionId: string) => Promise<void>;
}

export const SessionTranscriptPane: React.FC<SessionTranscriptPaneProps> = ({
  selectedSession,
  messages,
  loadingMessages,
  formatTimestamp,
  canResume = true,
  resumeBlockedReason = null,
  canMutate = false,
  onResumeChat,
  onRenameSession,
  onDeleteSession,
}) => {
  const [renaming, setRenaming] = useState(false);
  const [titleDraft, setTitleDraft] = useState('');

  const handleConfirmRename = async () => {
    if (!selectedSession || !onRenameSession || !titleDraft.trim()) return;
    await onRenameSession(selectedSession.session_id, titleDraft.trim());
    setRenaming(false);
  };

  const showResumeAction = Boolean(onResumeChat && selectedSession && selectedSession.source !== 'telegram');

  return (
    <div className="ws-surface" style={{ display: 'flex', flexDirection: 'column', minHeight: 0, height: '100%' }}>
      {selectedSession ? (
        <>
          <div
            style={{
              padding: '12px 16px',
              borderBottom: '1px solid var(--color-rule-soft)',
              background: 'var(--color-canvas)',
              display: 'flex',
              alignItems: 'center',
              justifyContent: 'space-between',
              flexWrap: 'wrap',
              gap: '10px',
              flexShrink: 0,
            }}
          >
            <div style={{ minWidth: 0 }}>
              <div style={{ display: 'flex', alignItems: 'center', gap: '8px', flexWrap: 'wrap' }}>
                {renaming ? (
                  <div style={{ display: 'inline-flex', alignItems: 'center', gap: '5px' }}>
                    <input
                      aria-label="Session title"
                      type="text"
                      value={titleDraft}
                      onChange={(e) => setTitleDraft(e.target.value)}
                      style={{
                        height: '28px',
                        padding: '0 8px',
                        fontSize: '12.5px',
                        borderRadius: '7px',
                        border: '1px solid var(--color-rule-strong)',
                        background: 'var(--color-well)',
                        color: 'var(--color-ink)',
                        outline: 'none',
                      }}
                    />
                    <button
                      type="button"
                      aria-label="Save session title"
                      data-tooltip="Save title"
                      onClick={() => void handleConfirmRename()}
                      className="editorial-btn editorial-btn-primary header-icon-btn monika-tooltip"
                    >
                      <Check size={13} />
                    </button>
                    <button
                      type="button"
                      aria-label="Cancel rename"
                      data-tooltip="Cancel"
                      onClick={() => setRenaming(false)}
                      className="editorial-btn header-icon-btn monika-tooltip"
                    >
                      <X size={13} />
                    </button>
                  </div>
                ) : (
                  <span style={{ fontSize: '13.5px', fontWeight: 600, color: 'var(--color-ink)', fontFamily: 'var(--font-sans)' }}>
                    {selectedSession.title || selectedSession.session_id}
                  </span>
                )}
                <span className="ws-pill" style={{ textTransform: 'capitalize' }}>
                  {selectedSession.channel || selectedSession.source}
                </span>
              </div>
              <div style={{ fontSize: '11px', color: 'var(--color-ink-muted)', marginTop: '2px', fontFamily: 'var(--font-mono)' }}>
                {messages.length} messages · Updated {formatTimestamp((selectedSession.last_active || selectedSession.first_active) ?? null)}
              </div>
            </div>

            <div style={{ display: 'flex', alignItems: 'center', gap: '6px', flexShrink: 0 }}>
              {showResumeAction && resumeBlockedReason && (
                <span className="ws-pill ws-pill--warn">{resumeBlockedReason}</span>
              )}
              {showResumeAction && (
                <button
                  type="button"
                  disabled={!canResume}
                  onClick={() => onResumeChat?.(selectedSession.session_id)}
                  aria-label="Resume"
                  data-tooltip={resumeBlockedReason || 'Resume'}
                  className="editorial-btn editorial-btn-primary header-icon-btn monika-tooltip"
                >
                  <Play size={13} />
                </button>
              )}
              {canMutate && onRenameSession && !renaming && (
                <button
                  type="button"
                  aria-label="Rename session"
                  data-tooltip="Rename session"
                  onClick={() => {
                    setTitleDraft(selectedSession.title || selectedSession.session_id);
                    setRenaming(true);
                  }}
                  className="editorial-btn header-icon-btn monika-tooltip"
                >
                  <Edit3 size={13} />
                </button>
              )}
              {canMutate && onDeleteSession && (
                <button
                  type="button"
                  aria-label="Delete session"
                  data-tooltip="Delete session"
                  onClick={() => void onDeleteSession(selectedSession.session_id)}
                  className="editorial-btn editorial-btn-danger header-icon-btn monika-tooltip monika-tooltip--right"
                >
                  <Trash2 size={13} />
                </button>
              )}
            </div>
          </div>

          <div
            className="telegraph-viewport"
            style={{
              flex: 1,
              minHeight: 0,
              overflowY: 'auto',
              padding: '18px 20px',
              display: 'flex',
              flexDirection: 'column',
              gap: '16px',
            }}
          >
            {loadingMessages && (
              <div style={{ textAlign: 'center', padding: '40px', color: 'var(--color-ink-muted)', fontSize: '12px' }}>
                Loading transcript...
              </div>
            )}

            {messages.length === 0 && !loadingMessages && (
              <div style={{ textAlign: 'center', padding: '40px', color: 'var(--color-ink-muted)', fontSize: '12px' }}>
                No messages recorded in this session.
              </div>
            )}

            {messages.map((m) => {
              const isUser = m.role === 'user';
              return (
                <div
                  key={m.id}
                  style={{
                    display: 'flex',
                    flexDirection: 'column',
                    alignItems: isUser ? 'flex-end' : 'flex-start',
                    gap: '4px',
                  }}
                >
                  <div
                    style={{
                      maxWidth: isUser ? '76%' : '88%',
                      padding: isUser ? '10px 15px' : '4px 2px',
                      borderRadius: isUser ? '16px 16px 4px 16px' : undefined,
                      background: isUser ? 'var(--color-well)' : 'transparent',
                      border: isUser ? '1px solid var(--color-rule-soft)' : 'none',
                      color: 'var(--color-ink)',
                      fontSize: '13.5px',
                      lineHeight: '1.65',
                      wordBreak: 'break-word',
                      fontFamily: 'var(--font-sans)',
                    }}
                  >
                    {isUser ? m.message : <MarkdownRenderer content={m.message} />}
                  </div>

                  <span style={{ fontSize: '10.5px', color: 'var(--color-ink-muted)', fontFamily: 'var(--font-mono)' }}>
                    {formatTimestamp(m.timestamp ?? null)}
                  </span>
                </div>
              );
            })}
          </div>
        </>
      ) : (
        <div
          style={{
            display: 'flex',
            flexDirection: 'column',
            alignItems: 'center',
            justifyContent: 'center',
            height: '100%',
            color: 'var(--color-ink-muted)',
            gap: '8px',
            padding: '32px',
          }}
        >
          <MessageSquare size={28} strokeWidth={1.5} style={{ opacity: 0.45 }} />
          <div style={{ fontSize: '13px', fontWeight: 600, color: 'var(--color-ink)' }}>No Session Selected</div>
          <div style={{ fontSize: '12px', maxWidth: '300px', textAlign: 'center' }}>
            Select a session on the left to inspect its transcript.
          </div>
        </div>
      )}
    </div>
  );
};
