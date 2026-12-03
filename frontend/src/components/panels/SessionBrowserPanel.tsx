import React, { useEffect, useState, useCallback } from 'react';
import { Card } from '../ui/Card';
import { api } from '../../lib/api';
import { fmt } from '../../lib/formatters';
import type { ConversationSessionItem, ConversationMessageItem } from '../../types/openapi';
import { Search, RefreshCw, Clock } from 'lucide-react';
import { useDashboardStore } from '../../store/dashboardStore';
import { requestResumeChatSession } from '../../hooks/useAgentChatWs';
import { SessionTranscriptPane } from './sessions/SessionTranscriptPane';

export const SessionBrowserPanel: React.FC = () => {
  const { userRole, setActiveTab } = useDashboardStore();
  const isAdmin = userRole === 'admin';
  const isOperatorOrAdmin = userRole === 'operator' || userRole === 'admin';

  const [sessions, setSessions] = useState<ConversationSessionItem[]>([]);
  const [selectedSessionId, setSelectedSessionId] = useState<string | null>(null);
  const [messages, setMessages] = useState<ConversationMessageItem[]>([]);
  const [loadingSessions, setLoadingSessions] = useState<boolean>(false);
  const [loadingMessages, setLoadingMessages] = useState<boolean>(false);
  const [filterSource, setFilterSource] = useState<'all' | 'dashboard' | 'telegram' | 'cli'>('all');
  const [searchQuery, setSearchQuery] = useState<string>('');
  const [error, setError] = useState<string | null>(null);

  const fetchSessions = useCallback(async () => {
    setLoadingSessions(true);
    setError(null);
    try {
      const data = await api.sessions(filterSource === 'all' ? undefined : filterSource, 100);
      const sessionList = Array.isArray(data) ? data : [];
      setSessions(sessionList);
      if (sessionList.length > 0) {
        setSelectedSessionId((prev) => prev || sessionList[0].session_id);
      }
    } catch (err: unknown) {
      const msg = err instanceof Error ? err.message : String(err);
      setError(`Failed to load sessions: ${msg}`);
    } finally {
      setLoadingSessions(false);
    }
  }, [filterSource]);

  useEffect(() => {
    fetchSessions();
  }, [fetchSessions]);

  useEffect(() => {
    if (!selectedSessionId) {
      setMessages([]);
      return;
    }

    let isMounted = true;
    const fetchMessages = async () => {
      setLoadingMessages(true);
      try {
        const msgs = await api.sessionMessages(selectedSessionId, 200);
        if (isMounted) {
          setMessages(Array.isArray(msgs) ? msgs : []);
        }
      } catch (err: unknown) {
        if (isMounted) {
          const msg = err instanceof Error ? err.message : String(err);
          setError(`Failed to load messages for session ${selectedSessionId}: ${msg}`);
        }
      } finally {
        if (isMounted) setLoadingMessages(false);
      }
    };

    fetchMessages();
    return () => {
      isMounted = false;
    };
  }, [selectedSessionId]);

  const filteredSessions = sessions.filter((s) => {
    if (!searchQuery) return true;
    const q = searchQuery.toLowerCase();
    return (
      s.session_id.toLowerCase().includes(q) ||
      Boolean(s.title && s.title.toLowerCase().includes(q)) ||
      (s.last_message && s.last_message.toLowerCase().includes(q))
    );
  });

  const selectedSession = sessions.find((s) => s.session_id === selectedSessionId);
  const formatTimestamp = (ts: string | null) => fmt.utc(ts);

  const isCrossChannelOrAdminOnly = Boolean(
    selectedSession &&
      !isAdmin &&
      (selectedSession.source !== 'dashboard' || selectedSession.session_id.startsWith('dash:admin:'))
  );
  const resumeBlockedReason = isCrossChannelOrAdminOnly
    ? 'ADMIN ONLY · CROSS-CHANNEL'
    : !isOperatorOrAdmin
      ? 'OPERATOR+ REQUIRED'
      : null;

  const handleResumeChat = (sid: string) => {
    requestResumeChatSession(sid);
    setActiveTab('chat');
  };

  const handleRenameSession = async (sid: string, newTitle: string) => {
    try {
      setError(null);
      await api.renameSession(sid, newTitle);
      await fetchSessions();
    } catch (err: unknown) {
      setError(`Failed to rename session: ${err instanceof Error ? err.message : String(err)}`);
    }
  };

  const handleDeleteSession = async (sid: string) => {
    try {
      setError(null);
      await api.deleteSession(sid);
      setSelectedSessionId(null);
      await fetchSessions();
    } catch (err: unknown) {
      setError(`Failed to delete session: ${err instanceof Error ? err.message : String(err)}`);
    }
  };

  return (
    <div style={{ display: 'flex', flexDirection: 'column', gap: '20px', height: 'calc(100vh - 120px)' }}>
      <Card
        className="ledger-card"
        padding="16px 20px"
        style={{
          display: 'flex',
          justifyContent: 'space-between',
          alignItems: 'center',
          flexShrink: 0,
          borderLeft: '3px solid var(--color-brass)',
        }}
      >
        <div>
          <span className="editorial-kicker">I. OPERATOR &amp; TELEGRAM TRANSCRIPT VAULT</span>
          <h2
            style={{
              fontFamily: 'var(--font-display)',
              fontSize: 'var(--text-title-lg)',
              fontWeight: 400,
              margin: '2px 0 0 0',
              color: 'var(--color-ink)',
              letterSpacing: '-0.02em',
            }}
          >
            Session History &amp; Transcript Archive
          </h2>
        </div>

        <div style={{ display: 'flex', alignItems: 'center', gap: '12px' }}>
          <div
            style={{
              display: 'inline-flex',
              alignItems: 'center',
              minHeight: '30px',
              boxSizing: 'border-box',
              background: 'var(--color-surface)',
              borderRadius: 'var(--radius-sm)',
              padding: '2px',
              border: '1px solid var(--color-border)',
              gap: '2px',
            }}
          >
            {(['all', 'dashboard', 'telegram', 'cli'] as const).map((src) => (
              <button
                key={src}
                type="button"
                onClick={() => setFilterSource(src)}
                style={{
                  minHeight: '24px',
                  display: 'inline-flex',
                  alignItems: 'center',
                  justifyContent: 'center',
                  padding: '2px 10px',
                  borderRadius: '1px',
                  border: 'none',
                  cursor: 'pointer',
                  fontSize: '11px',
                  fontWeight: 600,
                  textTransform: 'uppercase',
                  letterSpacing: '0.04em',
                  background: filterSource === src ? 'var(--color-brass)' : 'transparent',
                  color: filterSource === src ? 'var(--color-on-inverted)' : 'var(--color-ink-muted)',
                  fontFamily: 'var(--font-precision)',
                }}
              >
                {src}
              </button>
            ))}
          </div>

          <button
            onClick={() => fetchSessions()}
            disabled={loadingSessions}
            title="Refresh sessions"
            className="typewriter-btn"
            style={{
              display: 'inline-flex',
              alignItems: 'center',
              justifyContent: 'center',
              gap: '6px',
              height: '28px',
              boxSizing: 'border-box',
              padding: '0 14px',
              borderRadius: 'var(--radius-sm)',
              background: 'var(--color-surface)',
              border: '1px solid var(--color-border)',
              color: 'var(--color-ink)',
              cursor: loadingSessions ? 'not-allowed' : 'pointer',
              fontSize: '11px',
              textTransform: 'uppercase',
              letterSpacing: '0.04em',
              fontFamily: 'var(--font-precision)',
            }}
          >
            <RefreshCw size={12} className={loadingSessions ? 'spin-anim' : ''} />
            REFRESH
          </button>
        </div>
      </Card>

      {error && (
        <div
          style={{
            padding: '10px 14px',
            borderRadius: '2px',
            background: 'var(--color-surface-card)',
            border: '1px solid var(--color-loss)',
            borderLeft: '3px solid var(--color-loss)',
            color: 'var(--color-loss)',
            fontSize: '12px',
            fontFamily: 'var(--font-precision)',
          }}
        >
          {error}
        </div>
      )}

      <div style={{ display: 'grid', gridTemplateColumns: '360px 1fr', gap: '16px', flex: 1, minHeight: 0 }}>
        <Card className="ledger-card" padding="14px" style={{ display: 'flex', flexDirection: 'column', minHeight: 0 }}>
          <div
            style={{
              display: 'flex',
              alignItems: 'center',
              gap: '8px',
              background: 'var(--color-surface)',
              borderRadius: '2px',
              padding: '6px 10px',
              border: '1px solid var(--color-border)',
              marginBottom: '10px',
            }}
          >
            <Search size={13} color="var(--color-ink-muted)" />
            <input
              type="text"
              placeholder="Search session or dossier..."
              value={searchQuery}
              onChange={(e) => setSearchQuery(e.target.value)}
              style={{
                background: 'transparent',
                border: 'none',
                outline: 'none',
                color: 'var(--color-ink)',
                fontSize: '11px',
                width: '100%',
                fontFamily: 'var(--font-precision)',
              }}
            />
            {searchQuery && (
              <button
                onClick={() => setSearchQuery('')}
                style={{
                  background: 'none',
                  border: 'none',
                  color: 'var(--color-ink-muted)',
                  cursor: 'pointer',
                  fontSize: '11px',
                }}
              >
                ✕
              </button>
            )}
          </div>

          <div
            style={{
              fontSize: '11px',
              fontWeight: 700,
              color: 'var(--color-ink-muted)',
              textTransform: 'uppercase',
              letterSpacing: '0.05em',
              marginBottom: '8px',
              display: 'flex',
              justifyContent: 'space-between',
              fontFamily: 'var(--font-precision)',
            }}
          >
            <span>Sessions ({filteredSessions.length})</span>
            {loadingSessions && <span>Loading...</span>}
          </div>

          <div style={{ flex: 1, overflowY: 'auto', display: 'flex', flexDirection: 'column', gap: '6px' }}>
            {filteredSessions.length === 0 && !loadingSessions && (
              <div style={{ textAlign: 'center', padding: '32px 16px', color: 'var(--color-ink-muted)', fontSize: '12px' }}>
                No sessions recorded matching filter.
              </div>
            )}

            {filteredSessions.map((sess) => {
              const isSelected = sess.session_id === selectedSessionId;
              const isDash = sess.source === 'dashboard';

              return (
                <div
                  key={sess.session_id}
                  onClick={() => setSelectedSessionId(sess.session_id)}
                  style={{
                    padding: '10px 12px',
                    borderRadius: '2px',
                    border: isSelected ? '1px solid var(--color-brass)' : '1px solid var(--color-border)',
                    borderLeft: isSelected ? '3px solid var(--color-brass)' : '1px solid var(--color-border)',
                    background: isSelected ? 'var(--color-surface-card)' : 'var(--color-surface)',
                    cursor: 'pointer',
                    display: 'flex',
                    flexDirection: 'column',
                    gap: '4px',
                  }}
                >
                  <div style={{ display: 'flex', alignItems: 'center', justifyContent: 'space-between' }}>
                    <div style={{ display: 'flex', alignItems: 'center', gap: '6px' }}>
                      <span
                        style={{
                          display: 'inline-block',
                          width: '6px',
                          height: '6px',
                          borderRadius: '1px',
                          background: isDash ? 'var(--color-brass)' : 'var(--color-ink-muted)',
                        }}
                      />
                      <span
                        style={{
                          fontSize: '12px',
                          fontWeight: 700,
                          color: isSelected ? 'var(--color-brass)' : 'var(--color-ink)',
                          fontFamily: 'var(--font-precision)',
                        }}
                      >
                        {sess.title || sess.session_id}
                      </span>
                    </div>

                    <span
                      style={{
                        fontSize: '11px',
                        padding: '2px 5px',
                        borderRadius: '1px',
                        border: '1px solid var(--color-border)',
                        background: 'var(--color-surface)',
                        color: 'var(--color-ink-muted)',
                        fontWeight: 600,
                        textTransform: 'uppercase',
                        fontFamily: 'var(--font-precision)',
                      }}
                    >
                      {sess.source}
                    </span>
                  </div>

                  {sess.last_message && (
                    <div
                      style={{
                        fontSize: '11px',
                        color: 'var(--color-ink-muted)',
                        whiteSpace: 'nowrap',
                        overflow: 'hidden',
                        textOverflow: 'ellipsis',
                      }}
                    >
                      {sess.last_role === 'user' ? '» ' : '• '}
                      {sess.last_message}
                    </div>
                  )}

                  <div
                    style={{
                      display: 'flex',
                      alignItems: 'center',
                      justifyContent: 'space-between',
                      fontSize: '11px',
                      color: 'var(--color-ink-muted)',
                      fontFamily: 'var(--font-precision)',
                    }}
                  >
                    <div style={{ display: 'flex', alignItems: 'center', gap: '4px' }}>
                      <Clock size={10} />
                      <span>{formatTimestamp((sess.last_active || sess.first_active) ?? null)}</span>
                    </div>
                    <span
                      style={{
                        background: 'var(--color-surface)',
                        padding: '1px 4px',
                        borderRadius: '1px',
                        border: '1px solid var(--color-border)',
                        color: 'var(--color-ink-muted)',
                      }}
                    >
                      {sess.message_count} msgs
                    </span>
                  </div>
                </div>
              );
            })}
          </div>
        </Card>

        <SessionTranscriptPane
          selectedSession={selectedSession}
          messages={messages}
          loadingMessages={loadingMessages}
          formatTimestamp={formatTimestamp}
          canResume={!resumeBlockedReason}
          resumeBlockedReason={resumeBlockedReason}
          canMutate={isOperatorOrAdmin && !isCrossChannelOrAdminOnly}
          onResumeChat={handleResumeChat}
          onRenameSession={handleRenameSession}
          onDeleteSession={handleDeleteSession}
        />
      </div>
    </div>
  );
};
