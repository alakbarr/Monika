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
    fetchData();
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
      <div style={{ display: 'flex', flexDirection: 'column', gap: '16px' }}>
        <Skeleton height="90px" />
        <Skeleton height="350px" />
      </div>
    );
  }

  return (
    <div style={{ display: 'flex', flexDirection: 'column' }}>
      <div
        style={{
          display: 'flex',
          justifyContent: 'space-between',
          alignItems: 'flex-end',
          flexWrap: 'wrap',
          gap: '16px',
          borderBottom: '1px solid var(--color-rule)',
          paddingBottom: '14px',
          marginBottom: '16px',
        }}
      >
        <div>
          <div className="editorial-kicker">I. DIALECTIC ADJUDICATION</div>
          <h2
            style={{
              fontFamily: 'var(--font-display)',
              fontSize: '24px',
              fontWeight: 400,
              margin: '2px 0 0 0',
              color: 'var(--color-ink)',
            }}
          >
            Bull vs. Bear Dialectic Broadsheet
          </h2>
        </div>

        <div style={{ display: 'flex', alignItems: 'center', gap: '8px' }}>
          <div
            style={{
              display: 'inline-flex',
              alignItems: 'center',
              gap: '6px',
              height: '30px',
              background: 'var(--color-paper)',
              border: '1px solid var(--color-rule)',
              padding: '0 10px',
            }}
          >
            <Search size={12} color="var(--color-ink-muted)" />
            <input
              type="text"
              placeholder="Filter instrument..."
              value={symbolFilter}
              onChange={(e) => setSymbolFilter(e.target.value)}
              style={{
                background: 'transparent',
                border: 'none',
                color: 'var(--color-ink)',
                fontSize: '11px',
                outline: 'none',
                width: '130px',
                fontFamily: 'var(--font-precision)',
              }}
            />
          </div>

          <button onClick={() => fetchData(true)} disabled={refreshing} className="editorial-btn editorial-btn--ghost">
            <RefreshCw size={12} className={refreshing ? 'spin-anim' : ''} />
            {refreshing ? 'SYNCING...' : 'REFRESH'}
          </button>
        </div>
      </div>

      <div
        style={{
          display: 'grid',
          gridTemplateColumns: 'repeat(auto-fit, minmax(190px, 1fr))',
          borderTop: '1px solid var(--color-rule)',
          borderBottom: '1px solid var(--color-rule)',
          borderLeft: '1px solid var(--color-rule)',
          marginBottom: '20px',
          background: 'var(--color-paper-raised)',
        }}
      >
        <div style={{ padding: '14px 16px', borderRight: '1px solid var(--color-rule)' }}>
          <div className="editorial-kicker">ADJUDICATED DEBATES</div>
          <div className="tabular-nums" style={{ fontFamily: 'var(--font-display)', fontSize: '28px', color: 'var(--color-ink)', marginTop: '4px' }}>
            {totalDebates}
          </div>
          <div style={{ fontSize: '11px', color: 'var(--color-ink-muted)', fontFamily: 'var(--font-precision)' }}>
            Dialectic cycles recorded
          </div>
        </div>

        <div style={{ padding: '14px 16px', borderRight: '1px solid var(--color-rule)' }}>
          <div className="editorial-kicker">DIRECTIONAL SPLIT</div>
          <div style={{ display: 'flex', alignItems: 'baseline', gap: '8px', marginTop: '4px' }}>
            <span className="tabular-nums" style={{ fontFamily: 'var(--font-display)', fontSize: '28px', color: 'var(--color-profit)' }}>
              +{buyDecisions}
            </span>
            <span style={{ color: 'var(--color-ink-muted)', fontFamily: 'var(--font-precision)' }}>/</span>
            <span className="tabular-nums" style={{ fontFamily: 'var(--font-display)', fontSize: '28px', color: 'var(--color-loss)' }}>
              -{sellDecisions}
            </span>
          </div>
          <div style={{ fontSize: '11px', color: 'var(--color-ink-muted)', fontFamily: 'var(--font-precision)' }}>
            Bullish vs. Bearish verdicts
          </div>
        </div>

        <div style={{ padding: '14px 16px', borderRight: '1px solid var(--color-rule)' }}>
          <div className="editorial-kicker">MEAN CONVICTION</div>
          <div
            className="tabular-nums"
            style={{
              fontFamily: 'var(--font-display)',
              fontSize: '28px',
              color: Number(avgConfidence) >= 70 ? 'var(--color-profit)' : 'var(--color-ink)',
              marginTop: '4px',
            }}
          >
            {avgConfidence}%
          </div>
          <div style={{ fontSize: '11px', color: 'var(--color-ink-muted)', fontFamily: 'var(--font-precision)' }}>
            Post-arbitration confidence
          </div>
        </div>

        <div style={{ padding: '14px 16px', borderRight: '1px solid var(--color-rule)' }}>
          <div className="editorial-kicker">MEAN CONFLUENCE</div>
          <div className="tabular-nums" style={{ fontFamily: 'var(--font-display)', fontSize: '28px', color: 'var(--color-ink)', marginTop: '4px' }}>
            {avgConfluence}
          </div>
          <div style={{ fontSize: '11px', color: 'var(--color-ink-muted)', fontFamily: 'var(--font-precision)' }}>
            Macro + technical alignment
          </div>
        </div>
      </div>

      <div style={{ display: 'flex', flexDirection: 'column', gap: '12px' }}>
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
          <div
            style={{
              textAlign: 'center',
              padding: '36px',
              border: '1px solid var(--color-rule)',
              color: 'var(--color-ink-muted)',
              fontFamily: 'var(--font-precision)',
              fontSize: '12px',
            }}
          >
            No dialectic debate outcomes found matching filter.
          </div>
        )}
      </div>
    </div>
  );
};
