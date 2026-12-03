import React, { useCallback, useEffect, useState } from 'react';
import { BookOpen, ExternalLink, RefreshCw, Search, X } from 'lucide-react';
import { api } from '../../../lib/api';
import { fmt } from '../../../lib/formatters';
import { asArray, formatErrorMessage } from '../../../lib/safeCollection';
import { useDashboardStore } from '../../../store/dashboardStore';
import type { NewsFeedItem, NewsFetchFullResponse } from '../../../types/openapi';
import { Badge } from '../../ui/Badge';
import { Card } from '../../ui/Card';

const IMPACT_OPTIONS = ['', 'BREAKING', 'HIGH', 'MEDIUM', 'LOW'];

export const NewsFeedWorkspace: React.FC = () => {
  const userRole = useDashboardStore((s) => s.userRole);
  const [items, setItems] = useState<NewsFeedItem[]>([]);
  const [sources, setSources] = useState<string[]>([]);
  const [total, setTotal] = useState(0);
  const [loading, setLoading] = useState(true);
  const [errorMsg, setErrorMsg] = useState<string | null>(null);

  const [sourceFilter, setSourceFilter] = useState('');
  const [impactFilter, setImpactFilter] = useState('');
  const [symbolFilter, setSymbolFilter] = useState('');
  const [searchQuery, setSearchQuery] = useState('');
  const [excludeTwitter, setExcludeTwitter] = useState(true);
  const [offset, setOffset] = useState(0);

  const [selectedArticle, setSelectedArticle] = useState<NewsFeedItem | null>(null);
  const [fetchState, setFetchState] = useState<NewsFetchFullResponse | null>(null);
  const [fetchingFull, setFetchingFull] = useState(false);
  const [fetchError, setFetchError] = useState<string | null>(null);

  const loadFeed = useCallback(async () => {
    setLoading(true);
    setErrorMsg(null);
    try {
      const res = await api.newsFeed({
        source: sourceFilter || undefined,
        impact: impactFilter || undefined,
        symbol: symbolFilter.trim() || undefined,
        search: searchQuery.trim() || undefined,
        exclude_twitter: excludeTwitter,
        hours: 168,
        limit: 25,
        offset,
      });
      setItems(asArray<NewsFeedItem>(res.items));
      setSources(asArray<string>(res.sources));
      setTotal(res.total ?? 0);
    } catch (err) {
      setErrorMsg(formatErrorMessage(err));
    } finally {
      setLoading(false);
    }
  }, [sourceFilter, impactFilter, symbolFilter, searchQuery, excludeTwitter, offset]);

  useEffect(() => {
    void loadFeed();
  }, [loadFeed]);

  const handleOpenArticle = (item: NewsFeedItem) => {
    setSelectedArticle(item);
    setFetchState(null);
    setFetchError(null);
  };

  const handleFetchFullLive = async (newsId: number, force = false) => {
    setFetchingFull(true);
    setFetchError(null);
    try {
      const res = await api.fetchNewsFull(newsId, force);
      setFetchState(res);
      if (res.full_content) {
        setSelectedArticle((prev) =>
          prev && prev.id === newsId ? { ...prev, full_content: res.full_content, has_full_content: true } : prev,
        );
        setItems((prev) =>
          prev.map((row) =>
            row.id === newsId ? { ...row, full_content: res.full_content, has_full_content: true } : row,
          ),
        );
      }
    } catch (err) {
      setFetchError(formatErrorMessage(err));
    } finally {
      setFetchingFull(false);
    }
  };

  return (
    <div style={{ display: 'flex', flexDirection: 'column', gap: '20px' }}>
      <Card title={`INSTITUTIONAL RSS & NEWS FEED (${total})`} variant="yellow">
        <div style={{ display: 'flex', flexDirection: 'column', gap: '12px' }}>
          <div style={{ display: 'flex', gap: '8px', flexWrap: 'wrap', alignItems: 'center' }}>
            <div style={{ display: 'inline-flex', alignItems: 'center', gap: '6px', padding: '0 8px', height: '30px', background: 'var(--color-paper)', border: '1px solid var(--color-rule)' }}>
              <Search size={12} color="var(--color-ink-muted)" />
              <input
                type="text"
                aria-label="Search news headlines"
                placeholder="Search headline or topic..."
                value={searchQuery}
                onChange={(e) => {
                  setOffset(0);
                  setSearchQuery(e.target.value);
                }}
                style={{ background: 'transparent', border: 'none', outline: 'none', color: 'var(--color-ink)', fontSize: '11px', fontFamily: 'var(--font-mono)', width: '170px' }}
              />
            </div>

            <select
              aria-label="Filter news by source"
              value={sourceFilter}
              onChange={(e) => {
                setOffset(0);
                setSourceFilter(e.target.value);
              }}
              style={{ height: '30px', background: 'var(--color-paper)', border: '1px solid var(--color-rule)', color: 'var(--color-ink)', fontSize: '11px', fontFamily: 'var(--font-mono)', padding: '0 8px' }}
            >
              <option value="">All Sources</option>
              {sources.map((src) => (
                <option key={src} value={src}>
                  {src}
                </option>
              ))}
            </select>

            <select
              aria-label="Filter news by impact"
              value={impactFilter}
              onChange={(e) => {
                setOffset(0);
                setImpactFilter(e.target.value);
              }}
              style={{ height: '30px', background: 'var(--color-paper)', border: '1px solid var(--color-rule)', color: 'var(--color-ink)', fontSize: '11px', fontFamily: 'var(--font-mono)', padding: '0 8px' }}
            >
              {IMPACT_OPTIONS.map((imp) => (
                <option key={imp || 'all'} value={imp}>
                  {imp || 'All Impact'}
                </option>
              ))}
            </select>

            <input
              type="text"
              aria-label="Filter news by currency"
              placeholder="Currency (USD, XAU)..."
              value={symbolFilter}
              onChange={(e) => {
                setOffset(0);
                setSymbolFilter(e.target.value);
              }}
              style={{ height: '30px', background: 'var(--color-paper)', border: '1px solid var(--color-rule)', color: 'var(--color-ink)', fontSize: '11px', fontFamily: 'var(--font-mono)', padding: '0 8px', width: '130px' }}
            />

            <label style={{ display: 'inline-flex', alignItems: 'center', gap: '4px', fontSize: '11px', fontFamily: 'var(--font-mono)' }}>
              <input
                type="checkbox"
                checked={excludeTwitter}
                onChange={(e) => {
                  setOffset(0);
                  setExcludeTwitter(e.target.checked);
                }}
              />
              RSS Only
            </label>

            <button type="button" onClick={() => void loadFeed()} className="editorial-btn" disabled={loading}>
              <RefreshCw size={12} /> {loading ? 'LOADING...' : 'REFRESH'}
            </button>
          </div>

          {errorMsg && (
            <div role="alert" style={{ padding: '10px', border: '1px solid var(--color-loss)', color: 'var(--color-loss)', fontFamily: 'var(--font-mono)', fontSize: '11px' }}>
              News feed error: {errorMsg}
            </div>
          )}

          {!loading && items.length === 0 ? (
            <div style={{ padding: '24px', textAlign: 'center', color: 'var(--color-ink-muted)', fontSize: '12px' }}>
              — No RSS or news feed items match current filters —
            </div>
          ) : (
            <div style={{ display: 'flex', flexDirection: 'column', gap: '10px' }}>
              {items.map((item) => (
                <article
                  key={item.id}
                  style={{
                    padding: '12px 14px',
                    background: 'var(--color-paper-raised)',
                    border: '1px solid var(--color-rule)',
                    display: 'flex',
                    flexDirection: 'column',
                    gap: '6px',
                  }}
                >
                  <div style={{ display: 'flex', justifyContent: 'space-between', alignItems: 'center', flexWrap: 'wrap', gap: '8px' }}>
                    <div style={{ display: 'flex', alignItems: 'center', gap: '6px', flexWrap: 'wrap' }}>
                      <Badge variant="info" size="sm">
                        {item.source || 'RSS'}
                      </Badge>
                      {item.impact && (
                        <Badge variant={item.impact === 'BREAKING' || item.impact === 'HIGH' ? 'error' : 'warn'} size="sm">
                          {item.impact}
                        </Badge>
                      )}
                      {item.currency_tags && (
                        <span style={{ fontFamily: 'var(--font-mono)', fontSize: '11px', color: 'var(--color-brass)', fontWeight: 700 }}>
                          {item.currency_tags}
                        </span>
                      )}
                      {item.has_full_content && <Badge variant="profit" size="sm">FULL TEXT</Badge>}
                    </div>
                    <span className="tabular-nums" style={{ fontFamily: 'var(--font-mono)', fontSize: '11px', color: 'var(--color-ink-muted)' }}>
                      {fmt.utc(item.published_at || item.fetched_at)}
                    </span>
                  </div>

                  <h3 style={{ margin: 0, fontSize: '14px', fontWeight: 700, color: 'var(--color-ink)' }}>{item.title}</h3>
                  {item.summary && (
                    <p style={{ margin: 0, fontSize: '12px', color: 'var(--color-ink-soft)', lineHeight: 1.5 }}>{item.summary}</p>
                  )}

                  <div style={{ display: 'flex', gap: '8px', alignItems: 'center', marginTop: '4px' }}>
                    <button type="button" className="editorial-btn" onClick={() => handleOpenArticle(item)}>
                      <BookOpen size={12} /> Baca Artikel Penuh
                    </button>
                    {item.url && (
                      <a
                        href={item.url}
                        target="_blank"
                        rel="noopener noreferrer"
                        style={{ display: 'inline-flex', alignItems: 'center', gap: '4px', fontSize: '11px', fontFamily: 'var(--font-mono)', color: 'var(--color-text-info)' }}
                      >
                        Source URL <ExternalLink size={11} />
                      </a>
                    )}
                  </div>
                </article>
              ))}
            </div>
          )}

          {total > 25 && (
            <div style={{ display: 'flex', justifyContent: 'space-between', alignItems: 'center', fontFamily: 'var(--font-mono)', fontSize: '11px' }}>
              <button type="button" className="editorial-btn" disabled={offset === 0} onClick={() => setOffset((prev) => Math.max(0, prev - 25))}>
                PREV PAGE
              </button>
              <span>
                Showing {offset + 1}–{Math.min(offset + items.length, total)} of {total}
              </span>
              <button type="button" className="editorial-btn" disabled={offset + 25 >= total} onClick={() => setOffset((prev) => prev + 25)}>
                NEXT PAGE
              </button>
            </div>
          )}
        </div>
      </Card>

      {selectedArticle && (
        <div
          role="dialog"
          aria-label="Full Article Reader"
          style={{
            padding: '16px 20px',
            background: 'var(--color-paper-raised)',
            border: '2px solid var(--color-ink)',
            display: 'flex',
            flexDirection: 'column',
            gap: '12px',
          }}
        >
          <div style={{ display: 'flex', justifyContent: 'space-between', alignItems: 'flex-start', gap: '12px' }}>
            <div>
              <div className="editorial-kicker">FULL ARTICLE READER · {selectedArticle.source || 'RSS'}</div>
              <h3 style={{ margin: '4px 0 0 0', fontSize: '18px', fontFamily: 'var(--font-display)' }}>{selectedArticle.title}</h3>
            </div>
            <button type="button" aria-label="Close article reader" className="editorial-btn" onClick={() => setSelectedArticle(null)}>
              <X size={14} />
            </button>
          </div>

          <div style={{ display: 'flex', gap: '8px', alignItems: 'center', flexWrap: 'wrap' }}>
            {userRole !== 'viewer' && (
              <button
                type="button"
                className="editorial-btn editorial-btn-primary"
                disabled={fetchingFull}
                onClick={() => void handleFetchFullLive(selectedArticle.id, Boolean(selectedArticle.full_content))}
              >
                {fetchingFull ? 'Fetching Full Article...' : selectedArticle.full_content ? 'Re-fetch Live Body' : 'Fetch Full Article Live'}
              </button>
            )}
            {fetchState && (
              <Badge variant={fetchState.status === 'ok' ? 'profit' : fetchState.status === 'paywalled' ? 'warn' : 'error'}>
                {fetchState.status.toUpperCase()}
              </Badge>
            )}
            {fetchState?.detail && (
              <span style={{ fontSize: '11px', fontFamily: 'var(--font-mono)', color: 'var(--color-ink-muted)' }}>{fetchState.detail}</span>
            )}
          </div>

          {fetchError && (
            <div role="alert" style={{ fontSize: '11px', fontFamily: 'var(--font-mono)', color: 'var(--color-loss)' }}>
              {fetchError}
            </div>
          )}

          <div style={{ padding: '14px', background: 'var(--color-paper)', border: '1px solid var(--color-rule)', fontSize: '13px', lineHeight: 1.65, whiteSpace: 'pre-wrap' }}>
            {selectedArticle.full_content || selectedArticle.summary || 'No text body cached yet for this item.'}
          </div>
        </div>
      )}
    </div>
  );
};
