import React from 'react';
import { Card } from '../../ui/Card';
import { Badge } from '../../ui/Badge';
import type { FearGreedResponse, YieldsResponse } from '../../../types/openapi';

interface SentimentYieldsRowProps {
  fearGreed: FearGreedResponse | null;
  yields: YieldsResponse | null;
}

export const SentimentYieldsRow: React.FC<SentimentYieldsRowProps> = ({ fearGreed, yields }) => {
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

  return (
    <div style={{ display: 'grid', gridTemplateColumns: '1fr 1fr', gap: '20px' }}>
      <Card title="FEAR & GREED SENTIMENT BAROMETER" variant="coral">
        <div style={{ display: 'flex', flexDirection: 'column', gap: '14px' }}>
          <div style={{ display: 'flex', alignItems: 'center', justifyContent: 'space-between' }}>
            <div>
              <span style={{ fontSize: '32px', fontWeight: 900, fontFamily: 'var(--font-mono)' }}>
                {fearGreed?.current_value != null ? fearGreed.current_value : '—'}
              </span>
              <span style={{ fontSize: '14px', color: 'var(--color-ink-soft)', marginLeft: '6px' }}>/ 100</span>
            </div>
            <Badge
              variant={
                fearGreed?.current_value == null
                  ? 'neutral'
                  : fearGreed.current_value <= 25
                    ? 'error'
                    : fearGreed.current_value <= 45
                      ? 'warn'
                      : fearGreed.current_value >= 75
                        ? 'profit'
                        : 'neutral'
              }
              size="md"
            >
              {fearGreed?.classification?.toUpperCase() || 'UNVERIFIED FEED'}
            </Badge>
          </div>

          <div style={{ width: '100%', height: '8px', background: 'var(--color-rule)', borderRadius: '4px', overflow: 'hidden', position: 'relative' }}>
            <div
              style={{
                width: `${fearGreed?.current_value != null ? Math.min(Math.max(fearGreed.current_value, 0), 100) : 0}%`,
                height: '100%',
                background:
                  fearGreed?.current_value == null
                    ? 'transparent'
                    : fearGreed.current_value <= 25
                      ? 'var(--color-loss)'
                      : fearGreed.current_value <= 45
                        ? 'var(--color-warn)'
                        : fearGreed.current_value >= 75
                          ? 'var(--color-profit)'
                          : 'var(--color-ink-muted)',
                transition: 'width 0.4s ease',
              }}
            />
          </div>

          <div style={{ display: 'flex', justifyContent: 'space-between', fontSize: '11px', color: 'var(--color-ink-soft)', fontWeight: 600 }}>
            <span>0 (EXTREME FEAR)</span>
            <span>50 (NEUTRAL)</span>
            <span>100 (EXTREME GREED)</span>
          </div>

          <div style={{ fontSize: '11px', color: 'var(--color-ink)', background: 'var(--color-paper)', padding: '8px', borderRadius: '2px', border: '1px solid var(--color-rule)' }}>
            <strong>Signal:</strong> {fearGreed?.interpretation || 'Sentiment feed awaiting synchronization.'}
            {fearGreed?.wow_change != null && (
              <span style={{ marginLeft: '8px', color: fearGreed.wow_change >= 0 ? 'var(--color-profit)' : 'var(--color-loss)' }}>
                ({fearGreed.wow_change >= 0 ? '+' : ''}{fearGreed.wow_change} WoW)
              </span>
            )}
          </div>
        </div>
      </Card>

      <Card title="US TREASURY YIELDS & 2S10S INVERSION" variant="blue">
        <div style={{ display: 'flex', flexDirection: 'column', gap: '14px' }}>
          <div style={{ display: 'flex', alignItems: 'center', justifyContent: 'space-between', flexWrap: 'wrap', gap: '8px', paddingBottom: '10px', borderBottom: '1px solid var(--color-rule)' }}>
            <div>
              <span style={{ fontSize: '11px', color: 'var(--color-ink-soft)', textTransform: 'uppercase', fontWeight: 700 }}>2s10s Curve Spread:</span>
              <span
                style={{
                  fontSize: '22px',
                  fontWeight: 900,
                  fontFamily: 'var(--font-mono)',
                  marginLeft: '8px',
                  color: yields?.spread_2s10s == null ? 'var(--color-ink-muted)' : yields.is_inverted ? 'var(--color-loss)' : 'var(--color-profit)',
                }}
              >
                {yields?.spread_2s10s != null ? `${yields.spread_2s10s > 0 ? '+' : ''}${yields.spread_2s10s.toFixed(2)}%` : '—'}
              </span>
            </div>
            <Badge
              variant={yields?.spread_2s10s == null ? 'neutral' : yields.is_inverted ? 'error' : 'profit'}
              size="md"
            >
              {yields?.spread_2s10s == null ? 'NO YIELD FEED' : yields.is_inverted ? 'INVERTED (RECESSION RISK)' : 'NORMAL CURVE'}
            </Badge>
          </div>

          {benchmarks.length === 0 && inflationReal.length === 0 ? (
            <div style={{ background: 'var(--color-paper)', padding: '14px', borderRadius: 'var(--radius-xs)', border: '1px solid var(--color-rule)', fontSize: '11px', color: 'var(--color-ink-muted)', textAlign: 'center' }}>
              US Treasury yield curve telemetry not yet synchronized in database (Fail-Closed: no synthetic yields displayed).
            </div>
          ) : (
            <div style={{ display: 'flex', flexDirection: 'column', gap: '10px' }}>
              <div style={{ display: 'grid', gridTemplateColumns: `repeat(${Math.min(benchmarks.length, 5)}, 1fr)`, gap: '8px' }}>
                {benchmarks.slice(0, 5).map((t, idx) => (
                  <div key={idx} style={{ background: 'var(--color-paper)', padding: '8px 10px', borderRadius: '2px', border: '1px solid var(--color-rule)', textAlign: 'center' }}>
                    <div style={{ fontSize: '11px', color: 'var(--color-ink-soft)', fontWeight: 800 }}>{t.tenor ?? '—'}</div>
                    <div style={{ fontSize: '14px', fontWeight: 800, fontFamily: 'var(--font-mono)', marginTop: '2px', color: 'var(--color-ink)' }}>
                      {typeof t.yield_percent === 'number' ? `${t.yield_percent.toFixed(2)}%` : String(t.yield_percent ?? '—')}
                    </div>
                  </div>
                ))}
              </div>

              {inflationReal.length > 0 && (
                <div style={{ display: 'flex', gap: '8px', flexWrap: 'wrap' }}>
                  {inflationReal.map((t, idx) => {
                    const tenorStr = t.tenor;
                    const cleanTenorName =
                      tenorStr === '10Y_INFLATION'
                        ? '10Y Breakeven Inflation'
                        : tenorStr === '10Y_REAL'
                          ? '10Y Real TIPS Yield'
                          : tenorStr.replace(/_/g, ' ');
                    return (
                      <div key={idx} style={{ background: 'var(--color-surface)', padding: '4px 8px', borderRadius: '2px', border: '1px solid var(--color-rule)', fontSize: '11px', display: 'flex', alignItems: 'center', gap: '6px' }}>
                        <span style={{ color: 'var(--color-ink-soft)', fontWeight: 600 }}>{cleanTenorName}:</span>
                        <span className="tabular-nums" style={{ fontWeight: 800, color: 'var(--color-ink)' }}>
                          {typeof t.yield_percent === 'number' ? `${t.yield_percent.toFixed(2)}%` : String(t.yield_percent ?? '—')}
                        </span>
                      </div>
                    );
                  })}
                </div>
              )}
            </div>
          )}

          {yields?.global_bonds && yields.global_bonds.length > 0 && (
            <div style={{ display: 'flex', gap: '8px', flexWrap: 'wrap', fontSize: '11px', color: 'var(--color-ink-soft)', paddingTop: '4px' }}>
              {(yields.global_bonds as Array<{ country_tenor?: string; yield_percent?: number | string }>).map((b, idx) => (
                <div key={idx} style={{ background: 'var(--color-paper)', padding: '4px 8px', border: '1px solid var(--color-rule)', borderRadius: '2px', display: 'flex', alignItems: 'center', gap: '4px' }}>
                  <strong style={{ color: 'var(--color-ink)' }}>{(b.country_tenor ?? '').replace(/_/g, ' ')}:</strong>
                  <span className="tabular-nums" style={{ color: 'var(--color-ink)' }}>
                    {typeof b.yield_percent === 'number' ? `${b.yield_percent.toFixed(2)}%` : String(b.yield_percent ?? '—')}
                  </span>
                </div>
              ))}
            </div>
          )}
        </div>
      </Card>
    </div>
  );
};
