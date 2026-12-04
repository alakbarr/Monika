import React, { useEffect, useState, useCallback, useMemo } from 'react';
import { api } from '../../lib/api';
import { fmt } from '../../lib/formatters';
import type { ConversationSessionItem, ConversationMessageItem } from '../../types/openapi';
import { Search, RefreshCw, Clock, X } from 'lucide-react';
import { useDashboardStore } from '../../store/dashboardStore';
import { requestResumeChatSession } from '../../hooks/useAgentChatWs';
import { SessionTranscriptPane } from './sessions/SessionTranscriptPane';

const SOURCE_LABELS: Record<'all' | 'dashboard' | 'telegram' | 'cli', string> = {
  all: 'All',
  dashboard: 'Dashboard',
  telegram: 'Telegram',
  cli: 'CLI',
};

const cleanPreview = (text: string): string =>
  text
    .replace(/[*_`#]+/g, '')
    .replace(/\s+/g, ' ')
    .trim();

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
      setSelectedSessionId((prev) =>
        prev && sessionList.some((s) => s.session_id === prev)
          ? prev
          : (sessionList[0]?.session_id ?? null)
      );
    } catch (err: unknown) {
      const msg = err instanceof Error ? err.message : String(err);
      setError(`Failed to load sessions: ${msg}`);
    } finally {
      setLoadingSessions(false);
    }
  }, [filterSource]);

  useEffect(() => {
    void fetchSessions();
  }, [fetchSessions]);

  const filteredSessions = useMemo(
    () =>
      sessions.filter((s) => {
        if (!searchQuery) return true;
        const q = searchQuery.toLowerCase();
        return (
          s.session_id.toLowerCase().includes(q) ||
          Boolean(s.title && s.title.toLowerCase().includes(q)) ||
          Boolean(s.last_message && s.last_message.toLowerCase().includes(q))
        );
      }),
    [sessions, searchQuery]
  );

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

    void fetchMessages();
    return () => {
      isMounted = false;
    };
  }, [selectedSessionId]);

  const selectedSession = sessions.find((s) => s.session_id === selectedSessionId);
  const formatTimestamp = (ts: string | null) => fmt.utc(ts);

  const isCrossChannelOrAdminOnly = Boolean(
    selectedSession &&
      !isAdmin &&
      (selectedSession.source !== 'dashboard' || selectedSession.session_id.startsWith('dash:admin:'))
  );
  const resumeBlockedReason = isCrossChannelOrAdminOnly
    ? 'Admin only'
    : !isOperatorOrAdmin
      ? 'Operator+ required'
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
    <div style={{ display: 'flex', flexDirection: 'column', gap: '12px', height: 'calc(100vh - 188px)', minHeight: '460px' }}>
      {/* Slim Minimalist Toolbar */}
      <div style={{ display: 'flex', justifyContent: 'space-between', alignItems: 'center', flexWrap: 'wrap', gap: '10px', flexShrink: 0 }}>
        <div style={{ display: 'flex', alignItems: 'center', gap: '10px', flexWrap: 'wrap' }}>
          <div className="ws-seg-group" role="group" aria-label="Filter sessions by source">
            {(['all', 'dashboard', 'telegram', 'cli'] as const).map((src) => (
              <button
                key={src}
                type="button"
                onClick={() => setFilterSource(src)}
                className={`ws-seg-btn${filterSource === src ? ' ws-seg-btn--active' : ''}`}
              >
                {SOURCE_LABELS[src]}
              </button>
            ))}
          </div>
          <span style={{ fontSize: '11.5px', color: 'var(--color-ink-muted)', fontFamily: 'var(--font-mono)' }}>
            {loadingSessions ? 'Loading...' : `${filteredSessions.length} sessions`}
          </span>
        </div>

        <button
          type="button"
          onClick={() => void fetchSessions()}
          disabled={loadingSessions}
          aria-label="Refresh sessions"
          data-tooltip="Refresh sessions"
          className="editorial-btn header-icon-btn monika-tooltip monika-tooltip--right"
        >
          <RefreshCw size={13} className={loadingSessions ? 'spin-anim' : ''} />
        </button>
      </div>

      {error && (
        <div
          role="alert"
          style={{
            padding: '10px 14px',
            borderRadius: '8px',
            background: 'var(--color-loss-bg)',
            border: '1px solid var(--color-loss-border)',
            color: 'var(--color-loss)',
            fontSize: '12px',
            fontFamily: 'var(--font-sans)',
            flexShrink: 0,
          }}
        >
          {error}
        </div>
      )}

      {/* Split Pane: Fixed height with independent scrolling */}
      <div style={{ display: 'grid', gridTemplateColumns: '320px 1fr', gap: '14px', flex: 1, minHeight: 0, overflow: 'hidden' }}>
        <div className="ws-sidebar-pane">
          <div className="ws-input-box" style={{ width: '100%', background: 'var(--color-canvas)', flexShrink: 0 }}>
            <Search size={13} color="var(--color-ink-muted)" />
            <input
              type="text"
              placeholder="Search sessions..."
              value={searchQuery}
              onChange={(e) => setSearchQuery(e.target.value)}
              style={{ width: '100%' }}
            />
            {searchQuery && (
              <button
                type="button"
                aria-label="Clear session search"
                onClick={() => setSearchQuery('')}
                style={{
                  background: 'none',
                  border: 'none',
                  color: 'var(--color-ink-muted)',
                  cursor: 'pointer',
                  display: 'inline-flex',
                  alignItems: 'center',
                  padding: 0,
                  minWidth: '18px',
                  minHeight: '18px',
                }}
              >
                <X size={12} />
              </button>
            )}
          </div>

          <div style={{ flex: 1, minHeight: 0, overflowY: 'auto', display: 'flex', flexDirection: 'column', gap: '4px', marginTop: '8px', paddingRight: '2px' }}>
            {filteredSessions.length === 0 && !loadingSessions && (
              <div style={{ textAlign: 'center', padding: '32px 16px', color: 'var(--color-ink-muted)', fontSize: '12px' }}>
                No sessions matching filter.
              </div>
            )}

            {filteredSessions.map((sess) => {
              const isSelected = sess.session_id === selectedSessionId;
              return (
                <button
                  key={sess.session_id}
                  type="button"
                  onClick={() => setSelectedSessionId(sess.session_id)}
                  className={`ws-sidebar-item${isSelected ? ' ws-sidebar-item--active' : ''}`}
                >
                  <div style={{ display: 'flex', alignItems: 'center', justifyContent: 'space-between', gap: '6px', width: '100%' }}>
                    <span
                      style={{
                        fontSize: '12.5px',
                        fontWeight: 600,
                        color: 'var(--color-ink)',
                        fontFamily: 'var(--font-sans)',
                        whiteSpace: 'nowrap',
                        overflow: 'hidden',
                        textOverflow: 'ellipsis',
                      }}
                    >
                      {sess.title || sess.session_id}
                    </span>
                    <span className="ws-pill" style={{ fontSize: '10px', padding: '1px 6px', textTransform: 'capitalize' }}>
                      {sess.source}
                    </span>
                  </div>

                  {sess.last_message && (
                    <div
                      style={{
                        fontSize: '11.5px',
                        color: 'var(--color-ink-muted)',
                        fontFamily: 'var(--font-sans)',
                        whiteSpace: 'nowrap',
                        overflow: 'hidden',
                        textOverflow: 'ellipsis',
                        width: '100%',
                      }}
                    >
                      {cleanPreview(sess.last_message)}
                    </div>
                  )}

                  <div
                    style={{
                      display: 'flex',
                      alignItems: 'center',
                      justifyContent: 'space-between',
                      fontSize: '10.5px',
                      color: 'var(--color-ink-muted)',
                      fontFamily: 'var(--font-mono)',
                      width: '100%',
                    }}
                  >
                    <span style={{ display: 'inline-flex', alignItems: 'center', gap: '4px' }}>
                      <Clock size={10} />
                      <span>{formatTimestamp((sess.last_active || sess.first_active) ?? null)}</span>
                    </span>
                    <span>{sess.message_count} msgs</span>
                  </div>
                </button>
              );
            })}
          </div>
        </div>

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
