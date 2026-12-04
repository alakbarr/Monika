import React from 'react';
import { formatIndicatorValue } from '../../../lib/editorialFormatters';
import type { MarketStructureResponse } from '../../../types/openapi';

interface TechnicalSmcCardProps {
  selectedSymbol: string;
  techLoading: boolean;
  indicators: Record<string, unknown> | null;
  structure: MarketStructureResponse | null;
}

function directionPillClass(dir?: string | null): string {
  const lower = (dir || '').toLowerCase();
  if (lower.includes('bull')) return 'ws-pill ws-pill--gain';
  if (lower.includes('bear')) return 'ws-pill ws-pill--loss';
  return 'ws-pill';
}

export const TechnicalSmcCard: React.FC<TechnicalSmcCardProps> = ({
  selectedSymbol,
  techLoading,
  indicators,
  structure,
}) => {
  if (techLoading) {
    return (
      <div className="ws-surface ws-section-body" style={{ color: 'var(--color-ink-muted)', fontSize: '12.5px' }}>
        Fetching technical snapshot and market structure for {selectedSymbol}...
      </div>
    );
  }

  return (
    <div style={{ display: 'flex', flexDirection: 'column', gap: '16px' }}>
      <div className="ws-surface">
        <div className="ws-section-head">
          <span className="ws-section-title">
            Technical Indicators (H1) · <span style={{ fontFamily: 'var(--font-mono)' }}>{selectedSymbol}</span>
          </span>
        </div>
        <div className="ws-section-body">
          {indicators && Object.keys(indicators).length > 0 ? (
            <div style={{ display: 'grid', gridTemplateColumns: 'repeat(auto-fill, minmax(155px, 1fr))', gap: '10px' }}>
              {Object.entries(indicators).map(([k, v]) => {
                const formatted = formatIndicatorValue(k, v);
                return (
                  <div key={k} className="ws-mini-card" style={{ display: 'flex', flexDirection: 'column', justifyContent: 'space-between', gap: '3px' }}>
                    <div style={{ display: 'flex', alignItems: 'center', justifyContent: 'space-between', gap: '4px' }}>
                      <span className="ws-kpi-label">{formatted.label}</span>
                      {formatted.direction && formatted.direction !== 'flat' && (
                        <span style={{ fontSize: '11px', color: formatted.direction === 'rising' ? 'var(--color-gain)' : 'var(--color-loss)' }}>
                          {formatted.direction === 'rising' ? '▲' : '▼'}
                        </span>
                      )}
                    </div>
                    <div className="tabular-nums" style={{ fontSize: '14px', fontWeight: 700, fontFamily: 'var(--font-mono)', color: 'var(--color-ink)' }}>
                      {formatted.primary}
                    </div>
                    {formatted.sub && (
                      <div className="tabular-nums" style={{ fontSize: '11px', color: 'var(--color-ink-muted)', fontFamily: 'var(--font-mono)' }}>
                        {formatted.sub}
                      </div>
                    )}
                  </div>
                );
              })}
            </div>
          ) : (
            <div style={{ fontSize: '12.5px', color: 'var(--color-ink-muted)' }}>
              No indicator snapshot available for {selectedSymbol}.
            </div>
          )}
        </div>
      </div>

      <div className="ws-surface">
        <div className="ws-section-head">
          <span className="ws-section-title">
            Smart Money Concepts (H4) · <span style={{ fontFamily: 'var(--font-mono)' }}>{selectedSymbol}</span>
          </span>
        </div>
        <div className="ws-section-body" style={{ display: 'grid', gridTemplateColumns: 'repeat(auto-fit, minmax(230px, 1fr))', gap: '12px' }}>
          <div className="ws-mini-card">
            <div style={{ fontSize: '12px', fontWeight: 600, color: 'var(--color-ink)', marginBottom: '8px' }}>
              Order Blocks ({structure?.order_blocks?.length || 0})
            </div>
            <div style={{ display: 'flex', flexDirection: 'column', gap: '6px' }}>
              {structure?.order_blocks && structure.order_blocks.length > 0 ? (
                structure.order_blocks.slice(0, 3).map((ob, i) => (
                  <div key={i} style={{ display: 'flex', justifyContent: 'space-between', alignItems: 'center', fontSize: '11.5px' }}>
                    <span className={directionPillClass(ob.direction)}>
                      {(ob.direction || 'neutral').toUpperCase().replace(/_/g, ' ')}
                    </span>
                    <span className="tabular-nums" style={{ fontFamily: 'var(--font-mono)', color: 'var(--color-ink)' }}>
                      {ob.price_low?.toFixed(4)} – {ob.price_high?.toFixed(4)}
                    </span>
                  </div>
                ))
              ) : (
                <span style={{ fontSize: '11.5px', color: 'var(--color-ink-muted)' }}>No active order blocks</span>
              )}
            </div>
          </div>

          <div className="ws-mini-card">
            <div style={{ fontSize: '12px', fontWeight: 600, color: 'var(--color-ink)', marginBottom: '8px' }}>
              Structure Breaks ({structure?.structure_breaks?.length || 0})
            </div>
            <div style={{ display: 'flex', flexDirection: 'column', gap: '6px' }}>
              {structure?.structure_breaks && structure.structure_breaks.length > 0 ? (
                structure.structure_breaks.slice(0, 3).map((sb, i) => (
                  <div key={i} style={{ display: 'flex', justifyContent: 'space-between', alignItems: 'center', fontSize: '11.5px' }}>
                    <span className={directionPillClass(sb.direction)}>
                      {sb.type.replace(/_/g, ' ')} {sb.direction.replace(/_/g, ' ')}
                    </span>
                    <span className="tabular-nums" style={{ fontFamily: 'var(--font-mono)', color: 'var(--color-ink)' }}>
                      {sb.price?.toFixed(4)}
                    </span>
                  </div>
                ))
              ) : (
                <span style={{ fontSize: '11.5px', color: 'var(--color-ink-muted)' }}>No structure breaks detected</span>
              )}
            </div>
          </div>

          <div className="ws-mini-card">
            <div style={{ fontSize: '12px', fontWeight: 600, color: 'var(--color-ink)', marginBottom: '8px' }}>
              Fair Value Gaps ({structure?.fair_value_gaps?.length || 0})
            </div>
            <div style={{ display: 'flex', flexDirection: 'column', gap: '6px' }}>
              {structure?.fair_value_gaps && structure.fair_value_gaps.length > 0 ? (
                structure.fair_value_gaps.slice(0, 3).map((fvg, i) => (
                  <div key={i} style={{ display: 'flex', justifyContent: 'space-between', alignItems: 'center', fontSize: '11.5px' }}>
                    <span className={directionPillClass(fvg.direction)}>
                      {(fvg.direction || 'neutral').toUpperCase().replace(/_/g, ' ')}
                    </span>
                    <span className="tabular-nums" style={{ fontFamily: 'var(--font-mono)', color: 'var(--color-ink)' }}>
                      {(fvg.gap_low ?? fvg.bottom_price)?.toFixed(4)} – {(fvg.gap_high ?? fvg.top_price)?.toFixed(4)}
                    </span>
                  </div>
                ))
              ) : (
                <span style={{ fontSize: '11.5px', color: 'var(--color-ink-muted)' }}>No unfilled FVGs</span>
              )}
            </div>
          </div>
        </div>
      </div>
    </div>
  );
};
