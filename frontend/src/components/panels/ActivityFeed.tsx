import React, { useState } from 'react';
import { Badge } from '../ui/Badge';
import { Skeleton } from '../ui/Skeleton';
import { TelegraphDeskIcon } from '../ui/Icons';
import { useDashboardStore } from '../../store/dashboardStore';
import { fmt } from '../../lib/formatters';
import { EmptyState } from '../ui/EmptyState';

const FILTER_TABS = ['all', 'trading', 'analysis', 'risk', 'system'];

function parseLogDescription(raw: string) {
  if (!raw) return { text: '', json: null };
  const jsonMatch = raw.match(/(\{[\s\S]*\}|\[[\s\S]*\])/);
  if (jsonMatch) {
    try {
      const parsed = JSON.parse(jsonMatch[0]);
      const prefix = raw.slice(0, jsonMatch.index).trim();
      return {
        text: prefix || 'Structured system payload',
        json: JSON.stringify(parsed, null, 2),
      };
    } catch {
      // fallback if not valid JSON
    }
  }
  return { text: raw, json: null };
}

export const ActivityFeed: React.FC = () => {
  const { activity, loading } = useDashboardStore();
  const [filter, setFilter] = useState('all');
  const [isPaused, setIsPaused] = useState(false);
  const [frozenActivity, setFrozenActivity] = useState<typeof activity>([]);

  const activeSource = isPaused ? frozenActivity : activity;
  const filtered = filter === 'all' ? activeSource : activeSource.filter((a) => a.category === filter);
  const displayedRecords = filtered.slice(0, 200);
  const pendingCount = isPaused ? Math.max(0, activity.length - frozenActivity.length) : 0;

  const togglePause = () => {
    if (isPaused) {
      setIsPaused(false);
      setFrozenActivity([]);
    } else {
      setFrozenActivity([...activity]);
      setIsPaused(true);
    }
  };

  return (
    <section className="ws-surface" style={{ display: 'flex', flexDirection: 'column' }}>
      <div className="ws-section-head">
        <span className="ws-section-title">
          <TelegraphDeskIcon size={16} />
          <span>DISPATCH TELEGRAPH LOG</span>
        </span>
        <div className="ws-toolbar-group">
          {isPaused && <span className="ws-pill ws-pill--warn">STREAM FROZEN</span>}
          <Badge variant="neutral" dot={false}>
            {displayedRecords.length} RECORDS {filtered.length > 200 ? `(OF ${filtered.length})` : ''}
          </Badge>
        </div>
      </div>

      <div
        className="ws-toolbar"
        style={{
          padding: '10px 16px',
          borderBottom: '1px solid var(--color-rule-soft)',
          background: 'var(--color-well)',
        }}
      >
        <div className="ws-seg-group" style={{ flexWrap: 'wrap' }}>
          {FILTER_TABS.map((tab) => {
            const isActive = filter === tab;
            return (
              <button
                key={tab}
                type="button"
                onClick={() => setFilter(tab)}
                className={`ws-seg-btn ${isActive ? 'ws-seg-btn--active' : ''}`}
              >
                {tab.toUpperCase()}
              </button>
            );
          })}
        </div>

        {/* Stream Pause / Resume Control (WCAG 2.2.2 / UX-007) */}
        <button
          type="button"
          onClick={togglePause}
          aria-label={isPaused ? 'Resume live telegraph dispatches' : 'Pause live telegraph stream to read dispatches'}
          className={`ws-btn-subtle ${isPaused ? 'ws-btn-subtle--active' : ''}`}
          title="Pause or resume live incoming dispatch stream (WCAG 2.2.2)"
        >
          {isPaused ? `RESUME (${pendingCount > 0 ? `+${pendingCount}` : 'LIVE'})` : 'PAUSE'}
        </button>
      </div>

      <div style={{ maxHeight: '420px', overflowY: 'auto', fontFamily: 'var(--font-sans)' }}>
        {loading ? (
          <div style={{ padding: '16px', display: 'flex', flexDirection: 'column', gap: '10px' }}>
            {[1, 2, 3, 4].map((i) => (
              <Skeleton key={i} height="40px" />
            ))}
          </div>
        ) : displayedRecords.length === 0 ? (
          <EmptyState
            title="NO TELEGRAM DISPATCHES"
            message={filter === 'all' ? 'No activity records archived.' : `No activity records archived for category "${filter.toUpperCase()}".`}
            icon={<TelegraphDeskIcon size={22} />}
          />
        ) : (
          displayedRecords.map((item, idx) => (
            <ActivityRow key={item.id || idx} item={item} idx={idx} />
          ))
        )}
      </div>
    </section>
  );
};

const ActivityRow: React.FC<{ item: { id: number; timestamp?: string | null; category: string; description: string; actor: string }; idx: number }> = ({ item, idx }) => {
  const [showJson, setShowJson] = useState(false);
  const { text, json } = parseLogDescription(item.description);
  const badgeVariant = (
    item.category === 'trading' || item.category === 'risk' || item.category === 'analysis' || item.category === 'system'
      ? item.category
      : 'neutral'
  ) as 'trading' | 'risk' | 'analysis' | 'system' | 'neutral';

  return (
    <div
      style={{
        display: 'flex',
        gap: '12px',
        padding: '10px 16px',
        borderBottom: '1px solid var(--color-rule-soft)',
        background: idx % 2 === 1 ? 'var(--color-well)' : 'transparent',
      }}
    >
      <div style={{ flex: 1, minWidth: 0 }}>
        <div style={{ display: 'flex', justifyContent: 'space-between', alignItems: 'center', marginBottom: '4px' }}>
          <div style={{ display: 'flex', alignItems: 'center', gap: '6px' }}>
            <Badge variant={badgeVariant} size="sm" dot={false}>
              {item.category}
            </Badge>
            {json && (
              <button
                type="button"
                onClick={() => setShowJson(!showJson)}
                className={`ws-btn-subtle ${showJson ? 'ws-btn-subtle--active' : ''}`}
                style={{ minHeight: '22px', padding: '1px 7px', fontSize: '11px', fontFamily: 'var(--font-mono)' }}
              >
                {showJson ? 'HIDE RAW' : 'PAYLOAD'}
              </button>
            )}
          </div>
          <span className="tabular-nums" style={{ fontSize: '11.5px', fontFamily: 'var(--font-mono)', color: 'var(--color-ink-muted)' }}>
            {fmt.time(item.timestamp)}
          </span>
        </div>
        <p style={{ fontSize: '12.5px', color: 'var(--color-ink)', lineHeight: 1.5, margin: 0, wordBreak: 'break-word' }}>
          {text}
        </p>
        {showJson && json && (
          <pre
            style={{
              marginTop: '8px',
              padding: '8px 10px',
              background: 'var(--color-well-sunken)',
              border: '1px solid var(--color-rule-soft)',
              borderRadius: '8px',
              fontSize: '11px',
              fontFamily: 'var(--font-mono)',
              lineHeight: 1.45,
              overflowX: 'auto',
              maxHeight: '180px',
              color: 'var(--color-ink)',
            }}
          >
            {json}
          </pre>
        )}
      </div>
    </div>
  );
};
