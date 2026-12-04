import React from 'react';
import type { FearGreedResponse, YieldsResponse } from '../../../types/openapi';

function fearGreedPillClass(val: number | null | undefined): string {
  if (val == null) return 'ws-pill';
  if (val <= 25) return 'ws-pill ws-pill--loss';
  if (val <= 45) return 'ws-pill ws-pill--warn';
  if (val >= 75) return 'ws-pill ws-pill--gain';
  return 'ws-pill';
}

function fearGreedBarColor(val: number | null | undefined): string {
  if (val == null) return 'transparent';
  if (val <= 25) return 'var(--color-loss)';
  if (val <= 45) return 'var(--color-warn)';
  if (val >= 75) return 'var(--color-gain)';
  return 'var(--color-ink-muted)';
}

export const FearGreedCard: React.FC<{ fearGreed: FearGreedResponse | null }> = ({ fearGreed }) => (
  <div className="ws-surface">
    <div className="ws-section-head">
      <span className="ws-section-title">Fear &amp; Greed Sentiment Barometer</span>
      <span className={fearGreedPillClass(fearGreed?.current_value)}>
        {fearGreed?.classification?.toUpperCase() || 'UNVERIFIED FEED'}
      </span>
    </div>

    <div className="ws-section-body" style={{ display: 'flex', flexDirection: 'column', gap: '12px' }}>
      <div style={{ display: 'flex', alignItems: 'baseline', gap: '8px' }}>
        <span className="tabular-nums" style={{ fontSize: '32px', fontWeight: 800, fontFamily: 'var(--font-mono)', lineHeight: 1 }}>
          {fearGreed?.current_value != null ? fearGreed.current_value : '—'}
        </span>
        <span style={{ fontSize: '13px', fontFamily: 'var(--font-mono)', color: 'var(--color-ink-muted)' }}>/ 100</span>
        {fearGreed?.wow_change != null && (
          <span
            className={`ws-pill tabular-nums ${fearGreed.wow_change >= 0 ? 'ws-pill--gain' : 'ws-pill--loss'}`}
            style={{ marginLeft: 'auto', fontFamily: 'var(--font-mono)' }}
          >
            {fearGreed.wow_change >= 0 ? '+' : ''}{fearGreed.wow_change} WoW
          </span>
        )}
      </div>

      <div style={{ width: '100%', height: '8px', background: 'var(--color-rule-soft)', borderRadius: '99px', overflow: 'hidden' }}>
        <div
          style={{
            width: `${fearGreed?.current_value != null ? Math.min(Math.max(fearGreed.current_value, 0), 100) : 0}%`,
            height: '100%',
            background: fearGreedBarColor(fearGreed?.current_value),
            transition: 'width 0.4s ease',
          }}
        />
      </div>

      <div style={{ display: 'flex', justifyContent: 'space-between', fontSize: '11px', color: 'var(--color-ink-muted)' }}>
        <span>0 Extreme Fear</span>
        <span>50 Neutral</span>
        <span>100 Extreme Greed</span>
      </div>

      <div className="ws-mini-card" style={{ fontSize: '12px', color: 'var(--color-ink-secondary)', lineHeight: 1.5 }}>
        <strong style={{ color: 'var(--color-ink)' }}>Signal:</strong> {fearGreed?.interpretation || 'Sentiment feed awaiting synchronization.'}
      </div>
    </div>
  </div>
);

export const TreasuryYieldsCard: React.FC<{ yields: YieldsResponse | null }> = ({ yields }) => {
  const allTreasuries = (yields?.treasury_yields || []) as Array<{ tenor?: string; yield_percent?: number | string }>;
  const benchmarkOrder = ['3M', '6M', '1Y', '2Y', '5Y', '7Y', '10Y', '20Y', '30Y'];
  const benchmarks = allTreasuries
    .filter((t) => !(t.tenor ?? '').includes('_'))
    .sort((a, b) => {
      const ta = a.tenor ?? '';
      const tb = b.tenor ?? '';
      const idxA = benchmarkOrder.indexOf(ta);
      const idxB = benchmarkOrder.indexOf(tb);
      if (idxA !== -1 && idxB !== -1) return idxA - idxB;
      if (idxA !== -1) return -1;
      if (idxB !== -1) return 1;
      return ta.localeCompare(tb);
    });
  const inflationReal = allTreasuries.filter(
    (t): t is { tenor: string; yield_percent?: number | string } => typeof t.tenor === 'string' && t.tenor.includes('_'),
  );

  // Deduplicate sovereign global bonds keeping latest unique entry per country_tenor
  const uniqueGlobalBonds = (() => {
    const seen = new Map<string, { country_tenor: string; yield_percent?: number | string }>();
    for (const raw of (yields?.global_bonds || []) as Array<{ country_tenor?: string; yield_percent?: number | string }>) {
      const key = (raw.country_tenor ?? '').trim();
      if (key && !seen.has(key)) {
        seen.set(key, { country_tenor: key, yield_percent: raw.yield_percent });
      }
    }
    return Array.from(seen.values());
  })();

  return (
    <div className="ws-surface">
      <div className="ws-section-head">
        <span className="ws-section-title">US Treasury Yields &amp; 2s10s Curve</span>
        <div style={{ display: 'flex', alignItems: 'center', gap: '8px' }}>
          <strong
            className="tabular-nums"
            style={{
              fontFamily: 'var(--font-mono)',
              fontSize: '14px',
              color: yields?.spread_2s10s == null ? 'var(--color-ink-muted)' : yields.is_inverted ? 'var(--color-loss)' : 'var(--color-gain)',
            }}
          >
            {yields?.spread_2s10s != null ? `2s10s ${yields.spread_2s10s > 0 ? '+' : ''}${yields.spread_2s10s.toFixed(2)}%` : '2s10s —'}
          </strong>
          <span className={yields?.spread_2s10s == null ? 'ws-pill' : yields.is_inverted ? 'ws-pill ws-pill--loss' : 'ws-pill ws-pill--gain'}>
            {yields?.spread_2s10s == null ? 'NO YIELD FEED' : yields.is_inverted ? 'INVERTED' : 'NORMAL CURVE'}
          </span>
        </div>
      </div>

      <div className="ws-section-body" style={{ display: 'flex', flexDirection: 'column', gap: '12px' }}>
        {benchmarks.length === 0 && inflationReal.length === 0 ? (
          <div className="ws-mini-card" style={{ fontSize: '12px', color: 'var(--color-ink-muted)', textAlign: 'center' }}>
            US Treasury yield curve telemetry not yet synchronized in database (Fail-Closed: no synthetic yields displayed).
          </div>
        ) : (
          <div style={{ display: 'flex', flexDirection: 'column', gap: '10px' }}>
            <div style={{ display: 'grid', gridTemplateColumns: `repeat(${Math.min(Math.max(benchmarks.length, 1), 5)}, minmax(0, 1fr))`, gap: '8px' }}>
              {benchmarks.slice(0, 5).map((t, idx) => (
                <div key={idx} className="ws-mini-card" style={{ textAlign: 'center' }}>
                  <div className="ws-kpi-label">{t.tenor ?? '—'}</div>
                  <div className="tabular-nums" style={{ fontSize: '14px', fontWeight: 700, fontFamily: 'var(--font-mono)', marginTop: '2px', color: 'var(--color-ink)' }}>
                    {typeof t.yield_percent === 'number' ? `${t.yield_percent.toFixed(2)}%` : String(t.yield_percent ?? '—')}
                  </div>
                </div>
              ))}
            </div>

            {inflationReal.length > 0 && (
              <div style={{ display: 'flex', gap: '6px', flexWrap: 'wrap' }}>
                {inflationReal.map((t, idx) => {
                  const tenorStr = t.tenor;
                  const cleanTenorName =
                    tenorStr === '10Y_INFLATION'
                      ? '10Y Breakeven Inflation'
                      : tenorStr === '10Y_REAL'
                        ? '10Y Real TIPS Yield'
                        : tenorStr.replace(/_/g, ' ');
                  return (
                    <span key={idx} className="ws-pill tabular-nums" style={{ fontFamily: 'var(--font-mono)' }}>
                      {cleanTenorName}: {typeof t.yield_percent === 'number' ? `${t.yield_percent.toFixed(2)}%` : String(t.yield_percent ?? '—')}
                    </span>
                  );
                })}
              </div>
            )}
          </div>
        )}

        {uniqueGlobalBonds.length > 0 && (
          <div style={{ display: 'flex', flexDirection: 'column', gap: '6px', paddingTop: '8px', borderTop: '1px solid var(--color-rule-soft)' }}>
            <span className="ws-kpi-label">Global Sovereign Benchmarks (Latest)</span>
            <div style={{ display: 'grid', gridTemplateColumns: 'repeat(auto-fill, minmax(110px, 1fr))', gap: '6px' }}>
              {uniqueGlobalBonds.map((b) => (
                <div key={b.country_tenor} className="ws-mini-card" style={{ padding: '6px 9px', display: 'flex', justifyContent: 'space-between', alignItems: 'center', fontSize: '11.5px', fontFamily: 'var(--font-mono)' }}>
                  <span style={{ color: 'var(--color-ink-muted)' }}>{b.country_tenor.replace(/_/g, ' ')}</span>
                  <strong className="tabular-nums" style={{ color: 'var(--color-ink)' }}>
                    {typeof b.yield_percent === 'number' ? `${b.yield_percent.toFixed(2)}%` : String(b.yield_percent ?? '—')}
                  </strong>
                </div>
              ))}
            </div>
          </div>
        )}
      </div>
    </div>
  );
};

interface SentimentYieldsRowProps {
  fearGreed: FearGreedResponse | null;
  yields: YieldsResponse | null;
}

export const SentimentYieldsRow: React.FC<SentimentYieldsRowProps> = ({ fearGreed, yields }) => (
  <div style={{ display: 'grid', gridTemplateColumns: 'repeat(auto-fit, minmax(340px, 1fr))', gap: '16px' }}>
    <FearGreedCard fearGreed={fearGreed} />
    <TreasuryYieldsCard yields={yields} />
  </div>
);
