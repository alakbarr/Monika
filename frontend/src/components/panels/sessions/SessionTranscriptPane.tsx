import React from 'react';
import { Card } from '../../ui/Card';
import { Badge } from '../../ui/Badge';
import type { ConversationMessageItem, ConversationSessionItem } from '../../../types/openapi';
import { Bot, MessageSquare, User } from 'lucide-react';

interface SessionTranscriptPaneProps {
  selectedSession: ConversationSessionItem | undefined;
  messages: ConversationMessageItem[];
  loadingMessages: boolean;
  formatTimestamp: (ts: string | null) => string;
}

export const SessionTranscriptPane: React.FC<SessionTranscriptPaneProps> = ({
  selectedSession,
  messages,
  loadingMessages,
  formatTimestamp,
}) => (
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
            flexShrink: 0,
          }}
        >
          <div>
            <div style={{ display: 'flex', alignItems: 'center', gap: '8px' }}>
              <span style={{ fontSize: '13px', fontWeight: 700, color: 'var(--color-ink)', textTransform: 'uppercase', letterSpacing: '0.04em' }}>
                Docket: {selectedSession.session_id}
              </span>
              <Badge variant={selectedSession.source === 'dashboard' ? 'warn' : 'neutral'} size="sm">
                {selectedSession.source}
              </Badge>
            </div>
            <div style={{ fontSize: '11px', color: 'var(--color-ink-muted)', marginTop: '2px', fontFamily: 'var(--font-precision)' }}>
              Opened: {formatTimestamp(selectedSession.first_active ?? null)} · Last Entry: {formatTimestamp(selectedSession.last_active ?? null)} · Recorded Items: {messages.length}
            </div>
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
