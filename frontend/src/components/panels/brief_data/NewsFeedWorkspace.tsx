import React, { useCallback, useEffect, useRef, useState } from 'react';
import { BookOpen, ExternalLink, RefreshCw, Search, X } from 'lucide-react';
import { api } from '../../../lib/api';
import { fmt } from '../../../lib/formatters';
import { asArray, formatErrorMessage } from '../../../lib/safeCollection';
import { useDashboardStore } from '../../../store/dashboardStore';
import type { NewsFeedItem, NewsFetchFullResponse } from '../../../types/openapi';

const IMPACT_OPTIONS = ['', 'BREAKING', 'HIGH', 'MEDIUM', 'LOW'];
const IGNORED_TAGS = new Set(['NONE', 'NON', 'N/A', 'NULL', '-']);

function isMeaningfulTag(raw?: string | null): boolean {
  if (!raw) return false;
  return !IGNORED_TAGS.has(raw.trim().toUpperCase());
}

export const NewsFeedWorkspace: React.FC = () => {
  const isAuthenticated = useDashboardStore((s) => s.isAuthenticated);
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

  const loadSeqRef = useRef(0);
  const loadFeed = useCallback(async () => {
    const seq = ++loadSeqRef.current;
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
      if (seq !== loadSeqRef.current) return;
      setItems(asArray<NewsFeedItem>(res.items));
      setSources(asArray<string>(res.sources));
      setTotal(res.total ?? 0);
    } catch (err) {
      if (seq !== loadSeqRef.current) return;
      setErrorMsg(formatErrorMessage(err));
    } finally {
      if (seq === loadSeqRef.current) setLoading(false);
    }
  }, [sourceFilter, impactFilter, symbolFilter, searchQuery, excludeTwitter, offset]);

  useEffect(() => {
    void loadFeed();
    return () => {
      loadSeqRef.current += 1;
    };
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
    <div style={{ display: 'flex', flexDirection: 'column', gap: '16px' }}>
      <div className="ws-toolbar">
        <div className="ws-toolbar-group">
          <div className="ws-input-box">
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
              style={{ width: '175px' }}
            />
          </div>

          <select
            aria-label="Filter news by source"
            className="ws-select"
            value={sourceFilter}
            onChange={(e) => {
              setOffset(0);
              setSourceFilter(e.target.value);
            }}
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
            className="ws-select"
            value={impactFilter}
            onChange={(e) => {
              setOffset(0);
              setImpactFilter(e.target.value);
            }}
          >
            {IMPACT_OPTIONS.map((imp) => (
              <option key={imp || 'all'} value={imp}>
                {imp || 'All Impact'}
              </option>
            ))}
          </select>

          <div className="ws-input-box">
            <input
              type="text"
              aria-label="Filter news by currency"
              placeholder="Currency (USD, XAU)"
              value={symbolFilter}
              onChange={(e) => {
                setOffset(0);
                setSymbolFilter(e.target.value);
              }}
              style={{ width: '125px' }}
            />
          </div>

          <label className={`ws-consumer-chip ${excludeTwitter ? 'ws-consumer-chip--checked' : ''}`}>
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
        </div>

        <div className="ws-toolbar-group">
          <span className="tabular-nums ws-section-sub" style={{ fontFamily: 'var(--font-mono)' }}>
            {total.toLocaleString('en-US')} articles
          </span>
          <button
            type="button"
            onClick={() => void loadFeed()}
            className="ws-icon-btn monika-tooltip"
            aria-label="Refresh News"
            data-tooltip={loading ? 'Loading...' : 'Refresh News'}
            disabled={loading}
          >
            <RefreshCw size={13} className={loading ? 'spin-anim' : ''} />
          </button>
        </div>
      </div>

      {errorMsg && (
        <div role="alert" className="ws-surface ws-section-body" style={{ borderColor: 'var(--color-loss-border)', color: 'var(--color-loss)', fontSize: '12px', fontFamily: 'var(--font-mono)' }}>
          News feed error: {errorMsg}
        </div>
      )}

      {!loading && items.length === 0 ? (
        <div className="ws-surface" style={{ padding: '28px', textAlign: 'center', color: 'var(--color-ink-muted)', fontSize: '12.5px' }}>
          No RSS or news feed items match current filters.
        </div>
      ) : (
        <div style={{ display: 'flex', flexDirection: 'column', gap: '10px' }}>
          {items.map((item) => {
            const showImpact = isMeaningfulTag(item.impact);
            const showCurrency = isMeaningfulTag(item.currency_tags);
            const hasDistinctSummary =
              Boolean(item.summary) &&
              item.summary!.trim().toLowerCase() !== item.title.trim().toLowerCase();

            return (
              <article
                key={item.id}
                className="ws-surface ws-section-body"
                style={{ display: 'flex', flexDirection: 'column', gap: '8px' }}
              >
                <div style={{ display: 'flex', justifyContent: 'space-between', alignItems: 'center', flexWrap: 'wrap', gap: '8px' }}>
                  <div style={{ display: 'flex', alignItems: 'center', gap: '6px', flexWrap: 'wrap' }}>
                    <span className="ws-pill ws-pill--info">{item.source || 'RSS'}</span>
                    {showImpact && (
                      <span className={`ws-pill ${item.impact === 'BREAKING' || item.impact === 'HIGH' ? 'ws-pill--loss' : 'ws-pill--warn'}`}>
                        {item.impact}
                      </span>
                    )}
                    {showCurrency && (
                      <span className="ws-pill" style={{ fontFamily: 'var(--font-mono)' }}>
                        {item.currency_tags}
                      </span>
                    )}
                    {item.has_full_content && <span className="ws-pill ws-pill--gain">FULL TEXT</span>}
                  </div>
                  <span className="tabular-nums" style={{ fontFamily: 'var(--font-mono)', fontSize: '11px', color: 'var(--color-ink-muted)' }}>
                    {fmt.utc(item.published_at || item.fetched_at)}
                  </span>
                </div>

                <h3 style={{ margin: 0, fontFamily: 'var(--font-sans)', fontSize: '14px', fontWeight: 600, color: 'var(--color-ink)', lineHeight: 1.4 }}>
                  {item.title}
                </h3>

                {hasDistinctSummary && (
                  <p style={{ margin: 0, fontSize: '12.5px', color: 'var(--color-ink-secondary)', lineHeight: 1.55 }}>
                    {item.summary}
                  </p>
                )}

                <div style={{ display: 'flex', gap: '8px', alignItems: 'center', marginTop: '2px' }}>
                  <button type="button" className="ws-btn-subtle" onClick={() => handleOpenArticle(item)}>
                    <BookOpen size={12} /> Read Full
                  </button>
                  {item.url && (
                    <a
                      href={item.url}
                      target="_blank"
                      rel="noopener noreferrer"
                      className="ws-btn-subtle"
                    >
                      Source <ExternalLink size={11} />
                    </a>
                  )}
                </div>
              </article>
            );
          })}
        </div>
      )}

      {total > 25 && (
        <div className="ws-toolbar" style={{ fontFamily: 'var(--font-mono)', fontSize: '11.5px', color: 'var(--color-ink-muted)' }}>
          <button type="button" className="ws-btn-subtle" disabled={offset === 0} onClick={() => setOffset((prev) => Math.max(0, prev - 25))}>
            Previous
          </button>
          <span className="tabular-nums">
            Showing {offset + 1}–{Math.min(offset + items.length, total)} of {total}
          </span>
          <button type="button" className="ws-btn-subtle" disabled={offset + 25 >= total} onClick={() => setOffset((prev) => prev + 25)}>
            Next
          </button>
        </div>
      )}

      {selectedArticle && (
        <div
          role="dialog"
          aria-label="Full Article Reader"
          className="ws-surface"
          style={{ borderColor: 'var(--color-rule-strong)' }}
        >
          <div className="ws-section-head">
            <div>
              <span className="ws-section-sub">{selectedArticle.source || 'RSS'}</span>
              <h3 style={{ margin: '2px 0 0 0', fontSize: '15.5px', fontWeight: 600, fontFamily: 'var(--font-sans)', color: 'var(--color-ink)' }}>
                {selectedArticle.title}
              </h3>
            </div>
            <button
              type="button"
              aria-label="Close article reader"
              className="ws-icon-btn"
              onClick={() => setSelectedArticle(null)}
            >
              <X size={14} />
            </button>
          </div>

          <div className="ws-section-body" style={{ display: 'flex', flexDirection: 'column', gap: '12px' }}>
            <div style={{ display: 'flex', gap: '8px', alignItems: 'center', flexWrap: 'wrap' }}>
              {isAuthenticated && (
                <button
                  type="button"
                  className="ws-btn-subtle"
                  style={{ background: 'var(--color-ink)', color: 'var(--color-on-inverted)', borderColor: 'var(--color-ink)' }}
                  disabled={fetchingFull}
                  onClick={() => void handleFetchFullLive(selectedArticle.id, Boolean(selectedArticle.full_content))}
                >
                  {fetchingFull ? 'Fetching Full Article...' : selectedArticle.full_content ? 'Re-fetch Live Body' : 'Fetch Full Article Live'}
                </button>
              )}
              {fetchState && (
                <span className={`ws-pill ${fetchState.status === 'ok' ? 'ws-pill--gain' : fetchState.status === 'paywalled' ? 'ws-pill--warn' : 'ws-pill--loss'}`}>
                  {fetchState.status.toUpperCase()}
                </span>
              )}
              {fetchState?.detail && (
                <span style={{ fontSize: '11.5px', fontFamily: 'var(--font-mono)', color: 'var(--color-ink-muted)' }}>{fetchState.detail}</span>
              )}
            </div>

            {fetchError && (
              <div role="alert" style={{ fontSize: '12px', fontFamily: 'var(--font-mono)', color: 'var(--color-loss)' }}>
                {fetchError}
              </div>
            )}

            <div style={{ padding: '14px', background: 'var(--color-well)', borderRadius: '8px', border: '1px solid var(--color-rule-soft)', fontSize: '13px', lineHeight: 1.65, whiteSpace: 'pre-wrap' }}>
              {selectedArticle.full_content || selectedArticle.summary || 'No text body cached yet for this item.'}
            </div>
          </div>
        </div>
      )}
    </div>
  );
};
