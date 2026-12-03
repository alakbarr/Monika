import React, { useCallback, useEffect, useState } from 'react';
import { ExternalLink, RefreshCw, Search } from 'lucide-react';
import { api } from '../../../lib/api';
import { fmt } from '../../../lib/formatters';
import { asArray, formatErrorMessage } from '../../../lib/safeCollection';
import type { TwitterFeedItem, TwitterSessionHealth } from '../../../types/openapi';
import { Badge } from '../../ui/Badge';
import { Card } from '../../ui/Card';

export const TwitterFeedWorkspace: React.FC = () => {
  const [items, setItems] = useState<TwitterFeedItem[]>([]);
  const [handles, setHandles] = useState<string[]>([]);
  const [sessionHealth, setSessionHealth] = useState<TwitterSessionHealth | null>(null);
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

  const healthVariant =
    sessionHealth?.status === 'healthy' ? 'profit' : sessionHealth?.status === 'degraded' ? 'warn' : 'error';

  return (
    <div style={{ display: 'flex', flexDirection: 'column', gap: '20px' }}>
      <Card title={`X / TWITTER MACRO STREAM (${total})`} variant="blue">
        <div style={{ display: 'flex', flexDirection: 'column', gap: '12px' }}>
          <div style={{ display: 'flex', justifyContent: 'space-between', alignItems: 'center', flexWrap: 'wrap', gap: '10px', padding: '10px 12px', background: 'var(--color-paper)', border: '1px solid var(--color-rule)' }}>
            <div style={{ display: 'flex', alignItems: 'center', gap: '8px', flexWrap: 'wrap' }}>
              <span style={{ fontFamily: 'var(--font-mono)', fontSize: '11px', fontWeight: 700 }}>COOKIE SESSION HEALTH:</span>
              <Badge variant={healthVariant}>
                {sessionHealth ? sessionHealth.status.toUpperCase() : 'UNVERIFIED'}
              </Badge>
              {sessionHealth && (
                <span style={{ fontFamily: 'var(--font-mono)', fontSize: '11px', color: 'var(--color-ink-soft)' }}>
                  Active {sessionHealth.active_sessions}/{sessionHealth.total_sessions} · Quarantined {sessionHealth.quarantined_sessions}
                </span>
              )}
            </div>
            {sessionHealth && asArray<string>(sessionHealth.masked_sessions).length > 0 && (
              <span style={{ fontFamily: 'var(--font-mono)', fontSize: '11px', color: 'var(--color-ink-muted)' }}>
                Pool: {asArray<string>(sessionHealth.masked_sessions).join(', ')}
              </span>
            )}
          </div>

          <div style={{ display: 'flex', gap: '8px', flexWrap: 'wrap', alignItems: 'center' }}>
            <div style={{ display: 'inline-flex', alignItems: 'center', gap: '6px', padding: '0 8px', height: '30px', background: 'var(--color-paper)', border: '1px solid var(--color-rule)' }}>
              <Search size={12} color="var(--color-ink-muted)" />
              <input
                type="text"
                aria-label="Search tweets"
                placeholder="Search tweet text..."
                value={searchQuery}
                onChange={(e) => setSearchQuery(e.target.value)}
                style={{ background: 'transparent', border: 'none', outline: 'none', color: 'var(--color-ink)', fontSize: '11px', fontFamily: 'var(--font-mono)', width: '160px' }}
              />
            </div>

            <select
              aria-label="Filter tweets by handle"
              value={handleFilter}
              onChange={(e) => setHandleFilter(e.target.value)}
              style={{ height: '30px', background: 'var(--color-paper)', border: '1px solid var(--color-rule)', color: 'var(--color-ink)', fontSize: '11px', fontFamily: 'var(--font-mono)', padding: '0 8px' }}
            >
              <option value="">All Handles</option>
              {handles.map((h) => (
                <option key={h} value={h}>
                  @{h}
                </option>
              ))}
            </select>

            <input
              type="text"
              aria-label="Filter tweets by symbol"
              placeholder="Currency (USD, XAU)..."
              value={symbolFilter}
              onChange={(e) => setSymbolFilter(e.target.value)}
              style={{ height: '30px', background: 'var(--color-paper)', border: '1px solid var(--color-rule)', color: 'var(--color-ink)', fontSize: '11px', fontFamily: 'var(--font-mono)', padding: '0 8px', width: '130px' }}
            />

            <button type="button" onClick={() => void loadTweets()} className="editorial-btn" disabled={loading}>
              <RefreshCw size={12} /> {loading ? 'SYNCING...' : 'REFRESH'}
            </button>
          </div>

          {errorMsg && (
            <div role="alert" style={{ padding: '10px', border: '1px solid var(--color-loss)', color: 'var(--color-loss)', fontFamily: 'var(--font-mono)', fontSize: '11px' }}>
              Twitter feed error: {errorMsg}
            </div>
          )}

          {!loading && items.length === 0 ? (
            <div style={{ padding: '24px', textAlign: 'center', color: 'var(--color-ink-muted)', fontSize: '12px' }}>
              — No scraped X/Twitter dispatches match current filters —
            </div>
          ) : (
            <div style={{ display: 'grid', gridTemplateColumns: 'repeat(auto-fill, minmax(300px, 1fr))', gap: '12px' }}>
              {items.map((tw) => (
                <article
                  key={tw.id}
                  style={{
                    padding: '12px 14px',
                    background: 'var(--color-paper-raised)',
                    border: '1px solid var(--color-rule)',
                    display: 'flex',
                    flexDirection: 'column',
                    gap: '8px',
                  }}
                >
                  <div style={{ display: 'flex', justifyContent: 'space-between', alignItems: 'center', gap: '6px' }}>
                    <div style={{ display: 'flex', alignItems: 'center', gap: '6px', flexWrap: 'wrap' }}>
                      <strong style={{ fontFamily: 'var(--font-mono)', fontSize: '12px' }}>@{tw.handle}</strong>
                      {tw.is_repost && <Badge variant="warn" size="sm">REPOST</Badge>}
                      {tw.currency_tags && <Badge variant="neutral" size="sm">{tw.currency_tags}</Badge>}
                    </div>
                    <span className="tabular-nums" style={{ fontFamily: 'var(--font-mono)', fontSize: '11px', color: 'var(--color-ink-muted)' }}>
                      {fmt.utc(tw.published_at || tw.fetched_at)}
                    </span>
                  </div>

                  {tw.retweet_context && (
                    <div style={{ fontSize: '11px', color: 'var(--color-ink-muted)', fontStyle: 'italic' }}>{tw.retweet_context}</div>
                  )}

                  <p style={{ margin: 0, fontSize: '12.5px', lineHeight: 1.5, color: 'var(--color-ink)' }}>{tw.content}</p>

                  {asArray<string>(tw.media_urls).length > 0 && (
                    <div style={{ fontSize: '11px', fontFamily: 'var(--font-mono)', color: 'var(--color-ink-soft)' }}>
                      Attachments: {asArray<string>(tw.media_urls).length} image(s)
                    </div>
                  )}

                  {tw.url && (
                    <a
                      href={tw.url}
                      target="_blank"
                      rel="noopener noreferrer"
                      style={{ display: 'inline-flex', alignItems: 'center', gap: '4px', fontSize: '11px', fontFamily: 'var(--font-mono)', color: 'var(--color-text-info)' }}
                    >
                      View on X <ExternalLink size={11} />
                    </a>
                  )}
                </article>
              ))}
            </div>
          )}
        </div>
      </Card>
    </div>
  );
};
