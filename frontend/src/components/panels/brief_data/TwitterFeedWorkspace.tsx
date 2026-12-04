import React, { useCallback, useEffect, useState } from 'react';
import { ChevronDown, ChevronUp, ExternalLink, RefreshCw, Search } from 'lucide-react';
import { api } from '../../../lib/api';
import { fmt } from '../../../lib/formatters';
import { asArray, formatErrorMessage } from '../../../lib/safeCollection';
import type { TwitterFeedItem, TwitterSessionHealth } from '../../../types/openapi';

export const TwitterFeedWorkspace: React.FC = () => {
  const [items, setItems] = useState<TwitterFeedItem[]>([]);
  const [handles, setHandles] = useState<string[]>([]);
  const [sessionHealth, setSessionHealth] = useState<TwitterSessionHealth | null>(null);
  const [showPoolDetails, setShowPoolDetails] = useState(false);
  const [total, setTotal] = useState(0);
  const [loading, setLoading] = useState(true);
  const [errorMsg, setErrorMsg] = useState<string | null>(null);

  const [handleFilter, setHandleFilter] = useState('');
  const [symbolFilter, setSymbolFilter] = useState('');
  const [searchQuery, setSearchQuery] = useState('');

  const loadTweets = useCallback(async () => {
    setLoading(true);
    setErrorMsg(null);
    try {
      const res = await api.twitterFeed({
        handle: handleFilter || undefined,
        symbol: symbolFilter.trim() || undefined,
        search: searchQuery.trim() || undefined,
        hours: 168,
        limit: 50,
      });
      setItems(asArray<TwitterFeedItem>(res.items));
      setHandles(asArray<string>(res.handles));
      setSessionHealth(res.session_health);
      setTotal(res.total ?? 0);
    } catch (err) {
      setErrorMsg(formatErrorMessage(err));
    } finally {
      setLoading(false);
    }
  }, [handleFilter, symbolFilter, searchQuery]);

  useEffect(() => {
    void loadTweets();
  }, [loadTweets]);

  const healthPillClass =
    sessionHealth?.status === 'healthy'
      ? 'ws-pill ws-pill--gain'
      : sessionHealth?.status === 'degraded'
        ? 'ws-pill ws-pill--warn'
        : 'ws-pill ws-pill--loss';

  const maskedPool = sessionHealth ? asArray<string>(sessionHealth.masked_sessions) : [];

  return (
    <div style={{ display: 'flex', flexDirection: 'column', gap: '16px' }}>
      <div className="ws-toolbar">
        <div className="ws-toolbar-group">
          <div className="ws-input-box">
            <Search size={12} color="var(--color-ink-muted)" />
            <input
              type="text"
              aria-label="Search tweets"
              placeholder="Search tweet text..."
              value={searchQuery}
              onChange={(e) => setSearchQuery(e.target.value)}
              style={{ width: '165px' }}
            />
          </div>

          <select
            aria-label="Filter tweets by handle"
            className="ws-select"
            value={handleFilter}
            onChange={(e) => setHandleFilter(e.target.value)}
          >
            <option value="">All Handles</option>
            {handles.map((h) => (
              <option key={h} value={h}>
                @{h}
              </option>
            ))}
          </select>

          <div className="ws-input-box">
            <input
              type="text"
              aria-label="Filter tweets by symbol"
              placeholder="Currency (USD, XAU)"
              value={symbolFilter}
              onChange={(e) => setSymbolFilter(e.target.value)}
              style={{ width: '130px' }}
            />
          </div>
        </div>

        <div className="ws-toolbar-group">
          <button
            type="button"
            className={healthPillClass}
            style={{ cursor: 'pointer' }}
            aria-expanded={showPoolDetails}
            onClick={() => setShowPoolDetails((prev) => !prev)}
          >
            {sessionHealth
              ? `Sessions ${sessionHealth.active_sessions}/${sessionHealth.total_sessions}`
              : 'Sessions Unverified'}
            {showPoolDetails ? <ChevronUp size={11} /> : <ChevronDown size={11} />}
          </button>

          <span className="tabular-nums ws-section-sub" style={{ fontFamily: 'var(--font-mono)' }}>
            {total.toLocaleString('en-US')} tweets
          </span>

          <button
            type="button"
            onClick={() => void loadTweets()}
            className="ws-icon-btn monika-tooltip"
            aria-label="Refresh Twitter Stream"
            data-tooltip={loading ? 'Syncing...' : 'Refresh X Stream'}
            disabled={loading}
          >
            <RefreshCw size={13} className={loading ? 'spin-anim' : ''} />
          </button>
        </div>
      </div>

      {showPoolDetails && sessionHealth && (
        <div className="ws-surface ws-section-body" style={{ fontSize: '11.5px', fontFamily: 'var(--font-mono)', color: 'var(--color-ink-muted)', display: 'flex', flexWrap: 'wrap', gap: '12px', justifyContent: 'space-between' }}>
          <span>
            Status: <strong style={{ color: 'var(--color-ink)' }}>{sessionHealth.status.toUpperCase()}</strong> · Active {sessionHealth.active_sessions}/{sessionHealth.total_sessions} · Quarantined {sessionHealth.quarantined_sessions}
          </span>
          {maskedPool.length > 0 && <span>Pool: {maskedPool.join(', ')}</span>}
        </div>
      )}

      {errorMsg && (
        <div role="alert" className="ws-surface ws-section-body" style={{ borderColor: 'var(--color-loss-border)', color: 'var(--color-loss)', fontSize: '12px', fontFamily: 'var(--font-mono)' }}>
          Twitter feed error: {errorMsg}
        </div>
      )}

      {!loading && items.length === 0 ? (
        <div className="ws-surface" style={{ padding: '28px', textAlign: 'center', color: 'var(--color-ink-muted)', fontSize: '12.5px' }}>
          No scraped X/Twitter dispatches match current filters.
        </div>
      ) : (
        <div style={{ display: 'grid', gridTemplateColumns: 'repeat(auto-fill, minmax(305px, 1fr))', gap: '12px' }}>
          {items.map((tw) => (
            <article
              key={tw.id}
              className="ws-surface ws-section-body"
              style={{ display: 'flex', flexDirection: 'column', gap: '8px' }}
            >
              <div style={{ display: 'flex', justifyContent: 'space-between', alignItems: 'center', gap: '6px' }}>
                <div style={{ display: 'flex', alignItems: 'center', gap: '6px', flexWrap: 'wrap' }}>
                  <strong style={{ fontFamily: 'var(--font-mono)', fontSize: '12.5px' }}>@{tw.handle}</strong>
                  {tw.is_repost && <span className="ws-pill ws-pill--warn">REPOST</span>}
                  {tw.currency_tags && <span className="ws-pill" style={{ fontFamily: 'var(--font-mono)' }}>{tw.currency_tags}</span>}
                </div>
                <span className="tabular-nums" style={{ fontFamily: 'var(--font-mono)', fontSize: '11px', color: 'var(--color-ink-muted)' }}>
                  {fmt.utc(tw.published_at || tw.fetched_at)}
                </span>
              </div>

              {tw.retweet_context && (
                <div style={{ fontSize: '11px', color: 'var(--color-ink-muted)', fontStyle: 'italic' }}>{tw.retweet_context}</div>
              )}

              <p style={{ margin: 0, fontSize: '12.5px', lineHeight: 1.55, color: 'var(--color-ink-secondary)' }}>{tw.content}</p>

              {asArray<string>(tw.media_urls).length > 0 && (
                <div style={{ fontSize: '11px', fontFamily: 'var(--font-mono)', color: 'var(--color-ink-muted)' }}>
                  Attachments: {asArray<string>(tw.media_urls).length} image(s)
                </div>
              )}

              {tw.url && (
                <div style={{ marginTop: 'auto', paddingTop: '4px' }}>
                  <a
                    href={tw.url}
                    target="_blank"
                    rel="noopener noreferrer"
                    className="ws-btn-subtle"
                  >
                    View on X <ExternalLink size={11} />
                  </a>
                </div>
              )}
            </article>
          ))}
        </div>
      )}
    </div>
  );
};
