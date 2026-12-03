import React, { useState } from 'react';
import { Card } from '../../ui/Card';
import { Badge } from '../../ui/Badge';
import type { ConversationMessageItem, ConversationSessionItem } from '../../../types/openapi';
import { Bot, Check, Edit3, MessageSquare, Play, Trash2, User, X } from 'lucide-react';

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

  return (
  <Card className="ledger-card" padding="0" style={{ display: 'flex', flexDirection: 'column', minHeight: 0, overflow: 'hidden' }}>
    {selectedSession ? (
      <>
        <div
          style={{
            padding: '12px 16px',
            borderBottom: '1px solid var(--color-border)',
            background: 'var(--color-surface-card)',
            display: 'flex',
            alignItems: 'center',
            justifyContent: 'space-between',
            flexWrap: 'wrap',
            gap: '8px',
            flexShrink: 0,
          }}
        >
          <div>
            <div style={{ display: 'flex', alignItems: 'center', gap: '8px', flexWrap: 'wrap' }}>
              {renaming ? (
                <div style={{ display: 'inline-flex', alignItems: 'center', gap: '4px' }}>
                  <input
                    aria-label="Session title"
                    type="text"
                    value={titleDraft}
                    onChange={(e) => setTitleDraft(e.target.value)}
                    style={{ height: '24px', padding: '0 6px', fontSize: '12px', border: '1px solid var(--color-brass)', background: 'var(--color-paper-raised)', color: 'var(--color-ink)' }}
                  />
                  <button type="button" aria-label="Save session title" onClick={() => void handleConfirmRename()} className="editorial-btn editorial-btn-primary">
                    <Check size={11} />
                  </button>
                  <button type="button" aria-label="Cancel rename" onClick={() => setRenaming(false)} className="editorial-btn">
                    <X size={11} />
                  </button>
                </div>
              ) : (
                <span style={{ fontSize: '13px', fontWeight: 700, color: 'var(--color-ink)', letterSpacing: '0.02em' }}>
                  {selectedSession.title ? `${selectedSession.title} · ` : ''}Docket: {selectedSession.session_id}
                </span>
              )}
              <Badge variant={selectedSession.source === 'dashboard' ? 'warn' : 'neutral'} size="sm">
                {selectedSession.channel || selectedSession.source}
              </Badge>
            </div>
            <div style={{ fontSize: '11px', color: 'var(--color-ink-muted)', marginTop: '2px', fontFamily: 'var(--font-precision)' }}>
              Opened: {formatTimestamp(selectedSession.first_active ?? null)} · Last Entry: {formatTimestamp(selectedSession.last_active ?? null)} · Recorded Items: {messages.length}
            </div>
          </div>

          <div style={{ display: 'flex', alignItems: 'center', gap: '6px', flexWrap: 'wrap' }}>
            {resumeBlockedReason && (
              <span title={resumeBlockedReason}>
                <Badge variant="warn" size="sm">
                  {resumeBlockedReason}
                </Badge>
              </span>
            )}
            {onResumeChat && (
              <button
                type="button"
                disabled={!canResume}
                onClick={() => onResumeChat(selectedSession.session_id)}
                title={resumeBlockedReason || 'Lanjutkan sesi percakapan ini di Workspace Chat'}
                className="editorial-btn editorial-btn-primary"
                style={{ display: 'inline-flex', alignItems: 'center', gap: '4px' }}
              >
                <Play size={11} /> LANJUTKAN CHAT
              </button>
            )}
            {canMutate && onRenameSession && !renaming && (
              <button
                type="button"
                aria-label="Rename session"
                onClick={() => {
                  setTitleDraft(selectedSession.title || selectedSession.session_id);
                  setRenaming(true);
                }}
                className="editorial-btn"
              >
                <Edit3 size={11} /> RENAME
              </button>
            )}
            {canMutate && onDeleteSession && (
              <button
                type="button"
                aria-label="Delete session"
                onClick={() => void onDeleteSession(selectedSession.session_id)}
                className="editorial-btn"
                style={{ color: 'var(--color-ledger-red)' }}
              >
                <Trash2 size={11} /> DELETE
              </button>
            )}
          </div>
        </div>

        <div style={{ flex: 1, overflowY: 'auto', padding: '16px', display: 'flex', flexDirection: 'column', gap: '12px' }}>
          {loadingMessages && (
            <div style={{ textAlign: 'center', padding: '40px', color: 'var(--color-ink-muted)', fontFamily: 'var(--font-precision)', fontSize: '12px' }}>
              Loading transcript dossier...
            </div>
          )}

          {messages.length === 0 && !loadingMessages && (
            <div style={{ textAlign: 'center', padding: '40px', color: 'var(--color-ink-muted)', fontSize: '12px' }}>
              No entries recorded in this session.
            </div>
          )}

          {messages.map((m) => {
            const isUser = m.role === 'user';
            return (
              <div
                key={m.id}
                style={{
                  display: 'flex',
                  gap: '10px',
                  alignSelf: isUser ? 'flex-end' : 'flex-start',
                  maxWidth: isUser ? '85%' : '90%',
                }}
              >
                {!isUser && (
                  <div
                    style={{
                      width: 28,
                      height: 28,
                      borderRadius: '2px',
                      background: 'var(--color-surface-card)',
                      border: '1px solid var(--color-border)',
                      display: 'flex',
                      alignItems: 'center',
                      justifyContent: 'center',
                      color: 'var(--color-brass)',
                      flexShrink: 0,
                    }}
                  >
                    <Bot size={14} />
                  </div>
                )}

                <div
                  style={{
                    display: 'flex',
                    flexDirection: 'column',
                    gap: '4px',
                    alignItems: isUser ? 'flex-end' : 'flex-start',
                    width: '100%',
                  }}
                >
                  <div
                    style={{
                      padding: '10px 14px',
                      borderRadius: '2px',
                      background: isUser ? 'var(--color-surface-card)' : 'var(--color-surface)',
                      color: 'var(--color-ink)',
                      border: '1px solid var(--color-border)',
                      borderLeft: isUser ? '3px solid var(--color-brass)' : '3px solid var(--color-ink-muted)',
                      fontSize: '12px',
                      lineHeight: 1.5,
                      whiteSpace: 'pre-wrap',
                      wordBreak: 'break-word',
                      fontFamily: 'var(--font-precision)',
                    }}
                  >
                    {m.message}
                  </div>

                  <div style={{ display: 'flex', alignItems: 'center', gap: '8px', fontSize: '11px', color: 'var(--color-ink-muted)', fontFamily: 'var(--font-precision)' }}>
                    <span>{formatTimestamp(m.timestamp ?? null)}</span>
                  </div>
                </div>

                {isUser && (
                  <div
                    style={{
                      width: 28,
                      height: 28,
                      borderRadius: '2px',
                      background: 'var(--color-surface-card)',
                      border: '1px solid var(--color-border)',
                      display: 'flex',
                      alignItems: 'center',
                      justifyContent: 'center',
                      color: 'var(--color-ink)',
                      flexShrink: 0,
                    }}
                  >
                    <User size={14} />
                  </div>
                )}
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
          gap: '10px',
          padding: '32px',
        }}
      >
        <MessageSquare size={36} strokeWidth={1.5} />
        <div style={{ fontSize: '13px', fontWeight: 600, color: 'var(--color-ink)', textTransform: 'uppercase', letterSpacing: '0.04em' }}>
          No Session Selected
        </div>
        <div style={{ fontSize: '11px', maxWidth: '320px', textAlign: 'center', fontFamily: 'var(--font-precision)' }}>
          Select an entry from the dossier index on the left to review its transcript.
        </div>
      </div>
    )}
  </Card>
  );
};
