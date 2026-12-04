import React, { useEffect, useState, useCallback } from 'react';
import { Skeleton } from '../ui/Skeleton';
import { api } from '../../lib/api';
import type { DebateOutcomeItem } from '../../types/openapi';
import { RefreshCw, Search } from 'lucide-react';
import { DebateOutcomeCard } from './debates/DebateOutcomeCard';

export const DebateOutcomesPanel: React.FC = () => {
  const [loading, setLoading] = useState<boolean>(true);
  const [refreshing, setRefreshing] = useState<boolean>(false);
  const [debates, setDebates] = useState<DebateOutcomeItem[]>([]);
  const [symbolFilter, setSymbolFilter] = useState<string>('');
  const [expandedId, setExpandedId] = useState<number | null>(null);

  const fetchData = useCallback(async (isRefresh = false) => {
    if (isRefresh) setRefreshing(true);
    else setLoading(true);

    try {
      const res = await api.debateOutcomes(50);
      const items = res.items || [];
      setDebates(items);
      if (items.length > 0) {
        setExpandedId((prev) => (prev !== null ? prev : items[0].id));
      }
    } catch (err) {
      console.error('Failed to load debate outcomes data:', err);
    } finally {
      setLoading(false);
      setRefreshing(false);
    }
  }, []);

  useEffect(() => {
    void fetchData();
  }, [fetchData]);

  const toggleExpand = (id: number) => {
    setExpandedId((prev) => (prev === id ? null : id));
  };

  const totalDebates = debates.length;
  const buyDecisions = debates.filter((d) => d.decision?.toLowerCase() === 'buy').length;
  const sellDecisions = debates.filter((d) => d.decision?.toLowerCase() === 'sell').length;
  const avgConfidence =
    totalDebates > 0
      ? (
          debates.reduce((acc, d) => {
            const c = d.confidence ?? 0;
            return acc + (c <= 1 && c > 0 ? c * 100 : c);
          }, 0) / totalDebates
        ).toFixed(1)
      : '0.0';
  const avgConfluence =
    totalDebates > 0
      ? (debates.reduce((acc, d) => acc + (d.confluence_score || 0), 0) / totalDebates).toFixed(1)
      : '0.0';

  const filteredDebates = debates.filter((d) => {
    if (!symbolFilter.trim()) return true;
    return d.symbol ? d.symbol.toLowerCase().includes(symbolFilter.toLowerCase().trim()) : false;
  });

  if (loading) {
    return (
      <div style={{ display: 'flex', flexDirection: 'column', gap: '14px' }}>
        <Skeleton height="76px" />
        <Skeleton height="280px" />
      </div>
    );
  }

  return (
    <div style={{ display: 'flex', flexDirection: 'column', gap: '14px' }}>
      <div className="ws-toolbar">
        <span className="ws-section-title">Bull vs. Bear Dialectic Adjudication</span>

        <div className="ws-toolbar-group">
          <div className="ws-input-box">
            <Search size={12} color="var(--color-ink-muted)" />
            <input
              type="text"
              placeholder="Filter instrument..."
              value={symbolFilter}
              onChange={(e) => setSymbolFilter(e.target.value)}
              style={{ width: '140px' }}
            />
          </div>

          <button
            type="button"
            onClick={() => void fetchData(true)}
            disabled={refreshing}
            className="ws-icon-btn monika-tooltip"
            aria-label="Refresh Debates"
            data-tooltip={refreshing ? 'Syncing...' : 'Refresh Debates'}
          >
            <RefreshCw size={13} className={refreshing ? 'spin-anim' : ''} />
          </button>
        </div>
      </div>

      <div className="ws-kpi-strip">
        <div className="ws-kpi-cell">
          <span className="ws-kpi-label">Adjudicated Debates</span>
          <span className="ws-kpi-val tabular-nums">{totalDebates}</span>
          <span className="ws-kpi-sub">Dialectic cycles recorded</span>
        </div>

        <div className="ws-kpi-cell">
          <span className="ws-kpi-label">Directional Split</span>
          <div className="ws-kpi-val tabular-nums" style={{ display: 'flex', alignItems: 'baseline', gap: '6px' }}>
            <span style={{ color: 'var(--color-gain)' }}>+{buyDecisions}</span>
            <span style={{ color: 'var(--color-ink-muted)', fontWeight: 400 }}>/</span>
            <span style={{ color: 'var(--color-loss)' }}>-{sellDecisions}</span>
          </div>
          <span className="ws-kpi-sub">Bullish vs. Bearish verdicts</span>
        </div>

        <div className="ws-kpi-cell">
          <span className="ws-kpi-label">Mean Conviction</span>
          <span className="ws-kpi-val tabular-nums" style={{ color: Number(avgConfidence) >= 70 ? 'var(--color-gain)' : 'var(--color-ink)' }}>
            {avgConfidence}%
          </span>
          <span className="ws-kpi-sub">Post-arbitration confidence</span>
        </div>

        <div className="ws-kpi-cell">
          <span className="ws-kpi-label">Mean Confluence</span>
          <span className="ws-kpi-val tabular-nums">{avgConfluence}</span>
          <span className="ws-kpi-sub">Macro + technical alignment</span>
        </div>
      </div>

      <div style={{ display: 'flex', flexDirection: 'column', gap: '10px' }}>
        {filteredDebates.length > 0 ? (
          filteredDebates.map((item) => (
            <DebateOutcomeCard
              key={item.id}
              item={item}
              isExpanded={expandedId === item.id}
              onToggleExpand={toggleExpand}
            />
          ))
        ) : (
          <div className="ws-surface" style={{ textAlign: 'center', padding: '32px', color: 'var(--color-ink-muted)', fontSize: '12.5px' }}>
            No dialectic debate outcomes found matching filter.
          </div>
        )}
      </div>
    </div>
  );
};
