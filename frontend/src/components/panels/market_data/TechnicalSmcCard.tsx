import React from 'react';
import { Card } from '../../ui/Card';
import { Badge } from '../../ui/Badge';
import { formatIndicatorValue } from '../../../lib/editorialFormatters';
import type { MarketStructureResponse } from '../../../types/openapi';

interface TechnicalSmcCardProps {
  selectedSymbol: string;
  techLoading: boolean;
  indicators: Record<string, unknown> | null;
  structure: MarketStructureResponse | null;
}

export const TechnicalSmcCard: React.FC<TechnicalSmcCardProps> = ({
  selectedSymbol,
  techLoading,
  indicators,
  structure,
}) => (
  <Card title={`TECHNICAL INDICATORS & SMC MARKET STRUCTURE · ${selectedSymbol}`} variant="blue">
    {techLoading ? (
      <div style={{ padding: '16px', color: 'var(--color-ink-muted)' }}>
        Fetching technical snapshot and market structure for {selectedSymbol}...
      </div>
    ) : (
      <div style={{ display: 'flex', flexDirection: 'column', gap: '16px' }}>
        <div>
          <div style={{ fontSize: '11px', fontWeight: 800, color: 'var(--color-brass)', marginBottom: '8px', textTransform: 'uppercase', letterSpacing: '0.04em' }}>
            TECHNICAL INDICATORS (H1)
          </div>
          {indicators && Object.keys(indicators).length > 0 ? (
            <div style={{ display: 'grid', gridTemplateColumns: 'repeat(auto-fit, minmax(140px, 1fr))', gap: '8px' }}>
              {Object.entries(indicators).map(([k, v]) => {
                const formatted = formatIndicatorValue(k, v);
                return (
                  <div key={k} style={{ padding: '8px 10px', background: 'var(--color-paper)', border: '1px solid var(--color-rule)', borderRadius: '2px', display: 'flex', flexDirection: 'column', justifyContent: 'space-between' }}>
                    <div style={{ display: 'flex', alignItems: 'center', justifyContent: 'space-between', gap: '4px' }}>
                      <span style={{ fontSize: '11px', color: 'var(--color-ink-soft)', fontWeight: 700 }}>{formatted.label}</span>
                      {formatted.direction && formatted.direction !== 'flat' && (
                        <span style={{ fontSize: '10px', color: formatted.direction === 'rising' ? 'var(--color-profit)' : 'var(--color-loss)' }}>
                          {formatted.direction === 'rising' ? '▲' : '▼'}
                        </span>
                      )}
                    </div>
                    <div className="tabular-nums" style={{ fontSize: '13px', fontWeight: 800, color: 'var(--color-ink)', marginTop: '3px' }}>
                      {formatted.primary}
                    </div>
                    {formatted.sub && (
                      <div style={{ fontSize: '10px', color: 'var(--color-ink-muted)', marginTop: '2px', fontFamily: 'var(--font-mono)' }}>
                        {formatted.sub}
                      </div>
                    )}
                  </div>
                );
              })}
            </div>
          ) : (
            <div style={{ fontSize: '12px', color: 'var(--color-ink-muted)', fontStyle: 'italic' }}>
              No indicator snapshot available for {selectedSymbol}.
            </div>
          )}
        </div>

        <div>
          <div style={{ fontSize: '11px', fontWeight: 800, color: 'var(--color-brass)', marginBottom: '8px', textTransform: 'uppercase', letterSpacing: '0.04em' }}>
            SMART MONEY CONCEPTS (SMC) STRUCTURE (H4)
          </div>
          <div style={{ display: 'grid', gridTemplateColumns: 'repeat(auto-fit, minmax(220px, 1fr))', gap: '12px' }}>
            <div style={{ padding: '10px', background: 'var(--color-paper)', border: '1px solid var(--color-rule)', borderRadius: '2px' }}>
              <span style={{ fontSize: '11px', fontWeight: 700, color: 'var(--color-ink)' }}>
                Order Blocks ({structure?.order_blocks?.length || 0})
              </span>
              <div style={{ display: 'flex', flexDirection: 'column', gap: '4px', marginTop: '6px' }}>
                {structure?.order_blocks && structure.order_blocks.length > 0 ? (
                  structure.order_blocks.slice(0, 3).map((ob, i) => (
                    <div key={i} style={{ display: 'flex', justifyContent: 'space-between', fontSize: '11px' }}>
                      <Badge variant={ob.direction === 'bullish' ? 'profit' : 'loss'} size="sm">
                        {(ob.direction || 'neutral').toUpperCase().replace(/_/g, ' ')}
                      </Badge>
                      <span className="tabular-nums">{ob.price_low?.toFixed(4)} - {ob.price_high?.toFixed(4)}</span>
                    </div>
                  ))
                ) : (
                  <span style={{ fontSize: '11px', color: 'var(--color-ink-soft)' }}>No active order blocks</span>
                )}
              </div>
            </div>

            <div style={{ padding: '10px', background: 'var(--color-paper)', border: '1px solid var(--color-rule)', borderRadius: '2px' }}>
              <span style={{ fontSize: '11px', fontWeight: 700, color: 'var(--color-ink)' }}>
                Structure Breaks ({structure?.structure_breaks?.length || 0})
              </span>
              <div style={{ display: 'flex', flexDirection: 'column', gap: '4px', marginTop: '6px' }}>
                {structure?.structure_breaks && structure.structure_breaks.length > 0 ? (
                  structure.structure_breaks.slice(0, 3).map((sb, i) => (
                    <div key={i} style={{ display: 'flex', justifyContent: 'space-between', fontSize: '11px' }}>
                      <Badge variant="warn" size="sm">{sb.type.replace(/_/g, ' ')} {sb.direction.replace(/_/g, ' ')}</Badge>
                      <span className="tabular-nums">@{sb.price?.toFixed(4)}</span>
                    </div>
                  ))
                ) : (
                  <span style={{ fontSize: '11px', color: 'var(--color-ink-soft)' }}>No structure breaks detected</span>
                )}
              </div>
            </div>

            <div style={{ padding: '10px', background: 'var(--color-paper)', border: '1px solid var(--color-rule)', borderRadius: '2px' }}>
              <span style={{ fontSize: '11px', fontWeight: 700, color: 'var(--color-ink)' }}>
                Fair Value Gaps ({structure?.fair_value_gaps?.length || 0})
              </span>
              <div style={{ display: 'flex', flexDirection: 'column', gap: '4px', marginTop: '6px' }}>
                {structure?.fair_value_gaps && structure.fair_value_gaps.length > 0 ? (
                  structure.fair_value_gaps.slice(0, 3).map((fvg, i) => (
                    <div key={i} style={{ display: 'flex', justifyContent: 'space-between', fontSize: '11px' }}>
                      <Badge variant="neutral" size="sm">{(fvg.direction || 'neutral').replace(/_/g, ' ')}</Badge>
                      <span className="tabular-nums">
                        {(fvg.gap_low ?? fvg.bottom_price)?.toFixed(4)} - {(fvg.gap_high ?? fvg.top_price)?.toFixed(4)}
                      </span>
                    </div>
                  ))
                ) : (
                  <span style={{ fontSize: '11px', color: 'var(--color-ink-soft)' }}>No unfilled FVGs</span>
                )}
              </div>
            </div>
          </div>
        </div>
      </div>
    )}
  </Card>
);
